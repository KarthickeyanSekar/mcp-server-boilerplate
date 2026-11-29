"""Phase 4 auth (decision 0011): OAuth resource server, scopes, per-user limits, audit log."""

import asyncio
import json
import logging
import time

import httpx2 as httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import PyJWKClient
from jwt.algorithms import RSAAlgorithm

from mcp_server.application.authorization import AuthorizationPolicy, required_scope
from mcp_server.bootstrap import build_app
from mcp_server.config import AuthSettings, Settings
from mcp_server.domain.auth import InvalidToken
from mcp_server.infrastructure.jwt_verifier import JwksTokenVerifier
from mcp_server.infrastructure.ratelimit import Decision

from .test_interface import HEADERS, mcp_headers, rpc

ISSUER = "https://login.example.com/"
RESOURCE = "https://mcp.example.com/mcp"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeJwks(PyJWKClient):
    """PyJWKClient serving a local key set; counts fetches instead of calling the network."""

    def __init__(self, keys=((KEY, "k1"),)):
        super().__init__("https://login.example.com/jwks", cache_jwk_set=True, lifespan=600)
        self.fetches = 0
        self._set = {"keys": [{**json.loads(RSAAlgorithm.to_jwk(k.public_key())), "kid": kid, "alg": "RS256"}
                              for k, kid in keys]}

    def fetch_data(self):
        self.fetches += 1
        self.jwk_set_cache.put(self._set) if self.jwk_set_cache else None
        return self._set


def token(scope="catalog:read", sub="alice", key=KEY, kid="k1", alg="RS256", **claims):
    now = int(time.time())
    payload = {"iss": ISSUER, "aud": RESOURCE, "sub": sub, "iat": now, "exp": now + 300, "scope": scope,
               "client_id": "agent-1", **claims}
    return jwt.encode(payload, key, algorithm=alg, headers={"kid": kid})


def verifier(jwks=None):
    return JwksTokenVerifier(ISSUER, RESOURCE, "https://login.example.com/jwks", ["RS256"],
                             jwks_client=jwks or FakeJwks())


def auth_env(monkeypatch, mode):
    monkeypatch.setenv("MCP_AUTH_MODE", mode)
    monkeypatch.setenv("MCP_AUTH_ISSUER", ISSUER)
    monkeypatch.setenv("MCP_AUTH_JWKS_URL", "https://login.example.com/jwks")
    monkeypatch.setenv("MCP_AUTH_RESOURCE_URL", RESOURCE)


def make_app(monkeypatch, mode="required", limiters=None):
    auth_env(monkeypatch, mode)
    return build_app(Settings(), token_verifier=verifier(), limiters=limiters)


async def _requests(app, reqs):
    """Send (method, path, body, headers) requests inside one app lifespan (it can run only once)."""
    transport = httpx.ASGITransport(app=app)
    out = []
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as c:
        async with app.app.router.lifespan_context(app.app):
            for method, path, body, headers in reqs:
                if method == "GET":
                    out.append(await c.get(path, headers=headers or {}))
                else:
                    out.append(await c.post(path, content=json.dumps(body),
                                            headers={**HEADERS, **mcp_headers(body), **(headers or {})}))
    return out


async def _request(app, method="POST", path="/mcp", body=None, headers=None):
    return (await _requests(app, [(method, path, body, headers)]))[0]


def tool_req(name="get_product", args=None, bearer=None):
    body = rpc("tools/call", {"name": name, "arguments": args or {"sku": "SKU-1001"}})
    return ("POST", "/mcp", body, {"authorization": f"Bearer {bearer}"} if bearer else {})


def call(app, name="get_product", args=None, bearer=None):
    return asyncio.run(_requests(app, [tool_req(name, args, bearer)]))[0]


def calls(app, *reqs):
    return asyncio.run(_requests(app, list(reqs)))


# --- token validation -------------------------------------------------------------------

def test_valid_token_yields_principal():
    p = asyncio.run(verifier().verify(token(scope="catalog:read redis:read")))
    assert p.subject == "alice" and p.scopes == {"catalog:read", "redis:read"} and p.client_id == "agent-1"


def test_scp_list_claim_is_accepted():
    p = asyncio.run(verifier().verify(token(scope=None, scp=["catalog:read"])))
    assert p.scopes == {"catalog:read"}


@pytest.mark.parametrize("bad, reason", [
    (lambda: token(exp=int(time.time()) - 3600), "expired"),
    (lambda: token(aud="https://other.example.com/mcp"), "audience"),
    (lambda: token(iss="https://evil.example.com/"), "issuer"),
    (lambda: token(key=OTHER_KEY), "invalid"),
    (lambda: jwt.encode({"iss": ISSUER, "aud": RESOURCE, "sub": "x", "exp": int(time.time()) + 60},
                        "secret-secret-secret-secret-1234", algorithm="HS256", headers={"kid": "k1"}), "invalid"),
    (lambda: jwt.encode({"iss": ISSUER, "aud": RESOURCE, "sub": "x", "exp": int(time.time()) + 60},
                        None, algorithm="none", headers={"kid": "k1"}), "invalid"),
    (lambda: "not-a-jwt", "invalid"),
])
def test_bad_tokens_are_rejected(bad, reason):
    with pytest.raises(InvalidToken, match=reason):
        asyncio.run(verifier().verify(bad()))


def test_missing_sub_is_rejected():
    now = int(time.time())
    t = jwt.encode({"iss": ISSUER, "aud": RESOURCE, "exp": now + 60}, KEY, algorithm="RS256", headers={"kid": "k1"})
    with pytest.raises(InvalidToken):
        asyncio.run(verifier().verify(t))


def test_unknown_kid_refreshes_keys_at_most_once_per_interval():
    jwks = FakeJwks()
    v = verifier(jwks)
    asyncio.run(v.verify(token()))
    before = jwks.fetches
    for _ in range(5):
        with pytest.raises(InvalidToken):
            asyncio.run(v.verify(token(kid="unknown")))
    assert jwks.fetches - before <= 1


def test_symmetric_algorithms_cannot_be_configured():
    with pytest.raises(ValueError, match="HS256"):
        JwksTokenVerifier(ISSUER, RESOURCE, "https://x/jwks", ["HS256"], jwks_client=FakeJwks())


# --- config -----------------------------------------------------------------------------

def test_auth_off_by_default():
    assert Settings().auth.mode == "off"


def test_enabled_auth_needs_issuer_jwks_and_resource(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_MODE", "required")
    with pytest.raises(ValueError, match="MCP_AUTH_ISSUER"):
        AuthSettings()


def test_plain_http_jwks_is_rejected(monkeypatch):
    auth_env(monkeypatch, "required")
    monkeypatch.setenv("MCP_AUTH_JWKS_URL", "http://login.example.com/jwks")
    with pytest.raises(ValueError, match="https"):
        AuthSettings()


def test_unknown_mode_is_rejected(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_MODE", "maybe")
    with pytest.raises(ValueError, match="MCP_AUTH_MODE"):
        AuthSettings()


# --- policy -----------------------------------------------------------------------------

def test_scope_per_tool():
    assert required_scope("tools/call", "get_product") == "catalog:read"
    assert required_scope("tools/call", "redis_get") == "redis:read"
    assert required_scope("tools/call", "redis_set", frozenset({"redis_set"})) == "redis:write"
    assert required_scope("resources/read", "redis://keys/a") == "redis:read"
    assert required_scope("tools/list", None) is None


def test_anonymous_never_gets_write_scope():
    policy = AuthorizationPolicy("optional", frozenset({"catalog:read", "redis:write"}))
    assert "redis:write" not in policy.anonymous().scopes


# --- HTTP behaviour ---------------------------------------------------------------------

def test_required_mode_rejects_missing_token_with_challenge(monkeypatch):
    resp = call(make_app(monkeypatch))
    assert resp.status_code == 401
    challenge = resp.headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert 'resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource/mcp"' in challenge


def test_required_mode_accepts_valid_token(monkeypatch):
    resp = call(make_app(monkeypatch), bearer=token())
    assert resp.status_code == 200
    assert resp.json()["result"]["structuredContent"]["sku"] == "SKU-1001"


def test_invalid_token_gets_invalid_token_error(monkeypatch):
    resp = call(make_app(monkeypatch), bearer=token(aud="https://other.example.com/mcp"))
    assert resp.status_code == 401
    assert 'error="invalid_token"' in resp.headers["www-authenticate"]
    assert "eyJ" not in resp.text  # the token is never echoed


def test_missing_scope_is_403_insufficient_scope(monkeypatch):
    resp = call(make_app(monkeypatch), name="redis_get", args={"key": "a"}, bearer=token(scope="catalog:read"))
    assert resp.status_code == 403
    assert 'error="insufficient_scope"' in resp.headers["www-authenticate"]
    assert 'scope="redis:read"' in resp.headers["www-authenticate"]


def test_optional_mode_keeps_anonymous_reads(monkeypatch):
    assert call(make_app(monkeypatch, "optional")).status_code == 200


def test_optional_mode_still_rejects_bad_tokens(monkeypatch):
    assert call(make_app(monkeypatch, "optional"), bearer="garbage").status_code == 401


def test_optional_mode_anonymous_scopes_are_configurable(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_ANONYMOUS_SCOPES", "")
    resp = call(make_app(monkeypatch, "optional"))
    assert resp.status_code == 401 and 'scope="catalog:read"' in resp.headers["www-authenticate"]


def test_listing_tools_needs_only_authentication(monkeypatch):
    body = rpc("tools/list")
    anon, signed = calls(make_app(monkeypatch), ("POST", "/mcp", body, {}),
                         ("POST", "/mcp", body, {"authorization": f"Bearer {token(scope='')}"}))
    assert anon.status_code == 401 and signed.status_code == 200


@pytest.mark.parametrize("path", ["/.well-known/oauth-protected-resource",
                                  "/.well-known/oauth-protected-resource/mcp"])
def test_protected_resource_metadata(monkeypatch, path):
    resp = asyncio.run(_request(make_app(monkeypatch), "GET", path))
    assert resp.status_code == 200
    meta = resp.json()
    assert meta["resource"] == RESOURCE and meta["authorization_servers"] == [ISSUER]
    assert "catalog:read" in meta["scopes_supported"] and meta["bearer_methods_supported"] == ["header"]


def test_metadata_not_served_when_auth_off():
    resp = asyncio.run(_request(build_app(Settings()), "GET", "/.well-known/oauth-protected-resource"))
    assert resp.status_code != 200 or "authorization_servers" not in resp.text


class RecordingLimiter:
    def __init__(self):
        self.keys = []

    async def check(self, key):
        self.keys.append(key)
        return Decision(True, 0)


def test_rate_limit_keys_on_user_not_ip(monkeypatch):
    client = RecordingLimiter()
    app = make_app(monkeypatch, limiters=(RecordingLimiter(), client))
    calls(app, tool_req(bearer=token(sub="alice")), tool_req(bearer=token(sub="bob")),
          tool_req())  # anonymous: rejected, limited by IP
    assert client.keys[:2] == ["user:alice", "user:bob"]
    assert not client.keys[2].startswith("user:")


def test_audit_log_records_who_called_what(monkeypatch, caplog):
    app = make_app(monkeypatch)
    with caplog.at_level(logging.INFO, logger="mcp_server.audit"):
        calls(app, tool_req(bearer=token(sub="alice")),
              tool_req("redis_get", {"key": "a"}, bearer=token(sub="alice")))
    lines = [r for r in caplog.records if r.name == "mcp_server.audit"]
    assert [(r.subject, r.target, r.status) for r in lines] == [("alice", "get_product", 200),
                                                                 ("alice", "redis_get", 403)]
    assert all(r.client_id == "agent-1" for r in lines)
