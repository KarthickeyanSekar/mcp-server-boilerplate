"""Redis tools end to end over MCP, against fakeredis (decision 0007)."""

import asyncio
import json

import fakeredis
import pytest

from mcp_server.bootstrap import build_app
from mcp_server.config import Settings
from mcp_server.infrastructure.redis_keyspace import RedisKeyspaceReader
from tests.test_interface import _post, call, result, rpc

REDIS_TOOLS = {"redis_info", "redis_scan_keys", "redis_key_info", "redis_get", "redis_hgetall",
               "redis_lrange", "redis_xrange"}


@pytest.fixture
def redis():
    client = fakeredis.FakeAsyncRedis()

    async def seed():
        await client.set("app:cache:user:1", '{"name": "Ada"}', ex=300)
        await client.set("app:blob", b"\xff\xfe binary")
        await client.set("other:secret", "not yours")
        await client.hset("app:user:1", mapping={f"f{i}": f"v{i}" for i in range(8)})
        await client.rpush("app:queue", *[f"job-{i}" for i in range(30)])
        for i in range(5):
            await client.xadd("app:events", {"n": str(i)}, id=f"{i + 1}-0")
        await client.sadd("app:tags", "a", "b")
    asyncio.run(seed())
    return client


@pytest.fixture
def app(redis, monkeypatch):
    monkeypatch.setenv("MCP_REDIS_TOOLS_ENABLED", "true")
    monkeypatch.setenv("MCP_REDIS_TOOLS_KEY_PREFIX", "app:")
    monkeypatch.setenv("MCP_REDIS_TOOLS_MAX_RESULTS", "5")
    return lambda: build_app(Settings(), keyspace_reader=RedisKeyspaceReader(redis))  # one app per call


def data(resp):
    r = result(resp)
    assert not r.get("isError"), r["content"][0]["text"]
    return r.get("structuredContent") or json.loads(r["content"][0]["text"])


def error(resp):
    r = result(resp)
    assert r["isError"] is True
    return r["content"][0]["text"]


def test_tools_are_opt_in(monkeypatch):
    monkeypatch.delenv("MCP_REDIS_TOOLS_ENABLED", raising=False)
    tools = result(asyncio.run(_post(build_app(Settings()), rpc("tools/list"))))["tools"]
    assert not REDIS_TOOLS & {t["name"] for t in tools}


def test_enabled_tools_are_read_only_and_strict(app):
    tools = {t["name"]: t for t in result(asyncio.run(_post(app(), rpc("tools/list"))))["tools"]}
    assert REDIS_TOOLS <= set(tools)
    for name in REDIS_TOOLS:
        assert tools[name]["annotations"]["readOnlyHint"] is True
        assert tools[name]["inputSchema"]["additionalProperties"] is False
        assert tools[name].get("outputSchema")


def test_info_reports_limits(app):
    d = data(call(app(), "redis_info", {}))
    assert d["mode"] == "readonly" and d["key_prefix"] == "app:" and d["max_results"] == 5
    assert d["connected"] is True and "redis_get" in d["tools"]


def test_get_string_with_ttl(app):
    d = data(call(app(), "redis_get", {"key": "app:cache:user:1"}))
    assert d["value"] == '{"name": "Ada"}' and 0 < d["ttl_s"] <= 300 and d["binary"] is False


def test_binary_value_is_flagged(app):
    assert data(call(app(), "redis_get", {"key": "app:blob"}))["binary"] is True


def test_key_outside_prefix_is_refused(app):
    assert "prefix 'app:'" in error(call(app(), "redis_get", {"key": "other:secret"}))
    assert "prefix 'app:'" in error(call(app(), "redis_scan_keys", {"pattern": "*"}))


def test_scan_never_leaves_prefix_and_caps(app):
    d = data(call(app(), "redis_scan_keys", {}))
    assert d["keys"] and all(k.startswith("app:") for k in d["keys"]) and len(d["keys"]) <= 5


def test_wrong_type_names_the_right_tool(app):
    assert "Use redis_hgetall" in error(call(app(), "redis_get", {"key": "app:user:1"}))
    assert "no tool for set" in error(call(app(), "redis_get", {"key": "app:tags"}))


def test_missing_key_points_to_scan(app):
    assert "redis_scan_keys" in error(call(app(), "redis_key_info", {"key": "app:nope"}))


def test_key_info(app):
    d = data(call(app(), "redis_key_info", {"key": "app:queue"}))
    assert (d["type"], d["size"], d["ttl_s"]) == ("list", 30, None)


def test_hash_is_capped(app):
    d = data(call(app(), "redis_hgetall", {"key": "app:user:1"}))
    assert len(d["fields"]) == 5 and d["total_fields"] == 8 and d["truncated"] is True


def test_list_range_is_capped(app):
    d = data(call(app(), "redis_lrange", {"key": "app:queue", "start": 10, "count": 50}))
    assert d["items"] == [f"job-{i}" for i in range(10, 15)] and d["length"] == 30 and d["truncated"]


def test_stream_pages(app):
    first = data(call(app(), "redis_xrange", {"key": "app:events", "count": 3}))
    assert [e["id"] for e in first["entries"]] == ["1-0", "2-0", "3-0"] and first["next_start"] == "(3-0"
    rest = data(call(app(), "redis_xrange", {"key": "app:events", "start": first["next_start"]}))
    assert [e["id"] for e in rest["entries"]] == ["4-0", "5-0"] and rest["next_start"] is None


def test_redis_down_is_retryable_error(monkeypatch):
    monkeypatch.setenv("MCP_REDIS_TOOLS_ENABLED", "true")
    monkeypatch.setenv("MCP_DOWNSTREAM_TIMEOUT_S", "0.2")
    reader = RedisKeyspaceReader.from_url("redis://127.0.0.1:1/0", 0.2)  # nothing listens on port 1
    app = lambda: build_app(Settings(), keyspace_reader=reader)  # noqa: E731
    assert "not reachable" in error(call(app(), "redis_get", {"key": "x"}))
    assert data(call(app(), "redis_info", {}))["connected"] is False


# --- Prompts and resources (decision 0008) ------------------------------------------

def rpc_result(app, method, params=None):
    return result(asyncio.run(_post(app, rpc(method, params))))


def test_catalog_resource_and_prompt_always_present(monkeypatch):
    monkeypatch.delenv("MCP_REDIS_TOOLS_ENABLED", raising=False)
    mk = lambda: build_app(Settings())  # noqa: E731
    assert [r["uri"] for r in rpc_result(mk(), "resources/list")["resources"]] == ["catalog://categories"]
    body = rpc_result(mk(), "resources/read", {"uri": "catalog://categories"})["contents"][0]["text"]
    assert "accessories" in json.loads(body)["categories"]
    assert [p["name"] for p in rpc_result(mk(), "prompts/list")["prompts"]] == ["find_product"]
    msg = rpc_result(mk(), "prompts/get", {"name": "find_product", "arguments": {"need": "a quiet keyboard"}})
    assert "a quiet keyboard" in msg["messages"][0]["content"]["text"]


def test_redis_prompt_and_key_resource(app):
    assert {p["name"] for p in rpc_result(app(), "prompts/list")["prompts"]} == {"find_product", "debug_redis_key"}
    templates = rpc_result(app(), "resources/templates/list")["resourceTemplates"]
    assert [t["uriTemplate"] for t in templates] == ["redis://keys/{key}"]
    body = json.loads(rpc_result(app(), "resources/read", {"uri": "redis://keys/app:queue"})["contents"][0]["text"])
    assert body["info"]["type"] == "list" and len(body["value"]["items"]) == 5
    msg = rpc_result(app(), "prompts/get", {"name": "debug_redis_key",
                                            "arguments": {"key": "app:cache:user:1", "symptom": "stale name"}})
    assert "stale name" in msg["messages"][0]["content"]["text"]


def test_key_resource_respects_prefix(app):
    resp = asyncio.run(_post(app(), rpc("resources/read", {"uri": "redis://keys/other:secret"}))).json()
    assert "error" in resp and "prefix" in resp["error"]["message"]
