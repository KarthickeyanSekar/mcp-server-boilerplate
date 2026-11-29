"""Guarded Redis writes (decision 0012): dry run, confirmation, allow-list, scopes, idempotent retries."""

import asyncio
import logging

import fakeredis
import pytest

from mcp_server.application.keyspace_writes import CONFIRM_TTL_S, KeyspaceWriteService
from mcp_server.bootstrap import build_app
from mcp_server.config import Settings
from mcp_server.domain.errors import ConfirmationInvalid, KeyOutsidePrefix, WriteNotAllowed, WrongKeyType
from mcp_server.infrastructure.redis_keyspace import RedisKeyspaceReader, RedisKeyspaceWriter

from .test_auth import auth_env, calls, token, tool_req, verifier

SECRET = b"s" * 40


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def redis():
    client = fakeredis.FakeAsyncRedis()
    asyncio.run(client.set("app:cache:a", "old"))
    asyncio.run(client.hset("app:cache:h", "f", "1"))
    asyncio.run(client.rpush("app:cache:list", "x"))
    asyncio.run(client.set("app:locked", "keep"))
    return client


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def svc(redis, clock):
    return KeyspaceWriteService(RedisKeyspaceReader(redis), RedisKeyspaceWriter(redis), key_prefix="app:",
                                allowed_patterns=["app:cache:*"], max_value_bytes=100, secret=SECRET, clock=clock)


def run(coro):
    return asyncio.run(coro)


# --- service --------------------------------------------------------------------------

def test_first_call_is_a_dry_run(svc, redis):
    r = run(svc.set("app:cache:a", "new", None, "alice", None))
    assert not r.applied and r.before == "old" and r.after == "new" and r.confirmation
    assert r.expires_in_s == CONFIRM_TTL_S
    assert run(redis.get("app:cache:a")) == b"old"


def test_confirmed_call_applies(svc, redis):
    c = run(svc.set("app:cache:a", "new", 60, "alice", None)).confirmation
    r = run(svc.set("app:cache:a", "new", 60, "alice", c))
    assert r.applied and run(redis.get("app:cache:a")) == b"new" and 0 < run(redis.ttl("app:cache:a")) <= 60


def test_retry_of_applied_write_is_idempotent(svc, redis):
    c = run(svc.set("app:cache:a", "new", None, "alice", None)).confirmation
    run(svc.set("app:cache:a", "new", None, "alice", c))
    again = run(svc.set("app:cache:a", "new", None, "alice", c))
    assert again.applied and again.note == "Already applied."


@pytest.mark.parametrize("change", [
    lambda s, c: s.set("app:cache:a", "different", None, "alice", c),   # other value
    lambda s, c: s.set("app:cache:b", "new", None, "alice", c),         # other key
    lambda s, c: s.set("app:cache:a", "new", 5, "alice", c),            # other TTL
    lambda s, c: s.set("app:cache:a", "new", None, "mallory", c),       # other caller
])
def test_confirmation_is_bound_to_the_previewed_change(svc, change):
    c = run(svc.set("app:cache:a", "new", None, "alice", None)).confirmation
    with pytest.raises(ConfirmationInvalid):
        run(change(svc, c))


def test_value_changed_since_preview_is_refused(svc, redis):
    c = run(svc.set("app:cache:a", "new", None, "alice", None)).confirmation
    run(redis.set("app:cache:a", "someone else"))
    with pytest.raises(ConfirmationInvalid):
        run(svc.set("app:cache:a", "new", None, "alice", c))
    assert run(redis.get("app:cache:a")) == b"someone else"


def test_confirmation_expires(svc, clock):
    c = run(svc.set("app:cache:a", "new", None, "alice", None)).confirmation
    clock.t += CONFIRM_TTL_S + 1
    with pytest.raises(ConfirmationInvalid, match="expired"):
        run(svc.set("app:cache:a", "new", None, "alice", c))


def test_forged_confirmation_is_refused(svc):
    with pytest.raises(ConfirmationInvalid):
        run(svc.set("app:cache:a", "new", None, "alice", "9999999999.deadbeef"))


def test_allow_list_and_prefix(svc):
    with pytest.raises(WriteNotAllowed, match="not writable"):
        run(svc.set("app:locked", "x", None, "alice", None))
    with pytest.raises(KeyOutsidePrefix):
        run(svc.set("other:cache:a", "x", None, "alice", None))


def test_value_and_ttl_limits(svc):
    with pytest.raises(WriteNotAllowed, match="limit is 100"):
        run(svc.set("app:cache:a", "x" * 101, None, "alice", None))
    with pytest.raises(WriteNotAllowed, match="ttl_s"):
        run(svc.set("app:cache:a", "x", 0, "alice", None))


def test_set_never_overwrites_another_type(svc):
    with pytest.raises(WrongKeyType):
        run(svc.set("app:cache:list", "x", None, "alice", None))


def test_hset_two_step(svc, redis):
    p = run(svc.hset("app:cache:h", "f", "2", "alice", None))
    assert p.before == "1" and not p.applied
    run(svc.hset("app:cache:h", "f", "2", "alice", p.confirmation))
    assert run(redis.hget("app:cache:h", "f")) == b"2"


def test_delete_two_step_and_retry(svc, redis):
    p = run(svc.delete("app:cache:list", "alice", None))
    assert p.before == "<list>" and not p.applied
    assert run(svc.delete("app:cache:list", "alice", p.confirmation)).applied
    assert run(redis.exists("app:cache:list")) == 0
    assert run(svc.delete("app:cache:list", "alice", p.confirmation)).note == "Already applied."


def test_delete_missing_key_is_a_noop(svc):
    r = run(svc.delete("app:cache:nope", "alice", None))
    assert not r.applied and r.confirmation is None


def test_short_secret_is_refused(redis):
    with pytest.raises(ValueError, match="32 bytes"):
        KeyspaceWriteService(RedisKeyspaceReader(redis), RedisKeyspaceWriter(redis), key_prefix="",
                             allowed_patterns=["*"], max_value_bytes=10, secret=b"short")


# --- over MCP, with auth ----------------------------------------------------------------

@pytest.fixture
def app(redis, monkeypatch):
    auth_env(monkeypatch, "optional")
    for k, v in {"MCP_REDIS_TOOLS_ENABLED": "true", "MCP_REDIS_TOOLS_MODE": "readwrite",
                 "MCP_REDIS_TOOLS_KEY_PREFIX": "app:", "MCP_REDIS_TOOLS_WRITE_PATTERNS": "app:cache:*",
                 "MCP_REDIS_TOOLS_CONFIRM_SECRET": SECRET.decode()}.items():
        monkeypatch.setenv(k, v)
    return lambda: build_app(Settings(), keyspace_reader=RedisKeyspaceReader(redis), token_verifier=verifier())


WRITER = "catalog:read redis:read redis:write"


def out(resp):
    return resp.json()["result"]["structuredContent"]


def test_write_over_mcp_preview_then_apply(app, redis, caplog):
    args = {"key": "app:cache:a", "value": "new"}
    with caplog.at_level(logging.INFO, logger="mcp_server.audit"):
        preview, = calls(app(), tool_req("redis_set", args, bearer=token(scope=WRITER)))
        c = out(preview)["confirmation"]
        applied, = calls(app(), tool_req("redis_set", {**args, "confirmation": c}, bearer=token(scope=WRITER)))
    assert out(preview)["applied"] is False and out(applied)["applied"] is True
    assert run(redis.get("app:cache:a")) == b"new"
    writes = [r for r in caplog.records if r.msg == "redis_write"]
    assert len(writes) == 1 and writes[0].subject == "alice" and writes[0].key == "app:cache:a"


def test_write_needs_redis_write_scope(app):
    resp, = calls(app(), tool_req("redis_set", {"key": "app:cache:a", "value": "x"},
                                  bearer=token(scope="redis:read")))
    assert resp.status_code == 403 and 'scope="redis:write"' in resp.headers["www-authenticate"]


def test_anonymous_cannot_write_even_in_optional_mode(app):
    resp, = calls(app(), tool_req("redis_set", {"key": "app:cache:a", "value": "x"}))
    assert resp.status_code == 401


def test_spoofed_subject_header_is_ignored(app):
    req = tool_req("redis_set", {"key": "app:cache:a", "value": "x"})
    req[3]["x-mcp-auth-subject"] = "alice"
    resp, = calls(app(), req)
    assert resp.status_code == 401


def test_write_tools_listed_only_in_readwrite(app, monkeypatch):
    names = {t["name"] for t in calls(app(), ("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                                                                "params": {"_meta": {
                                                                    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                                                                    "io.modelcontextprotocol/clientCapabilities": {}}}},
                                                {}))[0].json()["result"]["tools"]}
    assert {"redis_set", "redis_hset", "redis_del"} <= names
