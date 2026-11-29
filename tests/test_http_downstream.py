"""DownstreamHttpClient and HttpProductRepository (decision 0014): offline, with a mock HTTP transport."""

import asyncio

import httpx2 as httpx
import pytest

from mcp_server.config import Settings
from mcp_server.domain.errors import DownstreamQuotaExceeded, DownstreamRejected, DownstreamUnavailable
from mcp_server.domain.models import ProductQuery
from mcp_server.infrastructure.http_downstream import ClientCredentials, DownstreamHttpClient
from mcp_server.infrastructure.http_product_repository import HttpProductRepository
from mcp_server.infrastructure.repository_decorators import DailyQuota
from mcp_server.infrastructure.resilience import CircuitBreaker

TOKEN_URL = "https://auth.example.com/token"
CREDS = ClientCredentials(TOKEN_URL, "client", "s3cret")


def _client(handler, **kw):
    transport = httpx.MockTransport(handler)
    return DownstreamHttpClient("https://api.example.com", name="test-api", timeout_s=1,
                                client=httpx.AsyncClient(transport=transport), **kw)


def test_retries_5xx_and_429_then_succeeds():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response([503, 429, 200][len(calls) - 1], json={"ok": True})

    assert asyncio.run(_client(handler).get_json("/x")) == {"ok": True}
    assert len(calls) == 3


def test_404_is_none_and_400_is_rejected_without_retry():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(404 if req.url.path == "/missing" else 400, json={"detail": "secret input"})

    client = _client(handler)
    assert asyncio.run(client.get_json("/missing")) is None
    with pytest.raises(DownstreamRejected) as exc:
        asyncio.run(client.get_json("/bad"))
    assert "secret input" not in str(exc.value)  # never echo downstream bodies
    assert len(calls) == 2


def test_persistent_failure_is_unavailable_and_opens_the_breaker():
    breaker = CircuitBreaker(failure_threshold=2, reset_timeout_s=60)
    client = _client(lambda req: httpx.Response(500), breaker=breaker, attempts=2)
    with pytest.raises(DownstreamUnavailable):
        asyncio.run(client.get_json("/x"))
    assert breaker.state == "open"
    with pytest.raises(DownstreamUnavailable, match="CircuitOpenError"):
        asyncio.run(client.get_json("/x"))


def test_transport_errors_are_unavailable():
    def handler(req):
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(DownstreamUnavailable):
        asyncio.run(_client(handler, attempts=1).get_json("/x"))


def test_non_idempotent_post_is_not_retried():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(503)

    with pytest.raises(DownstreamUnavailable):
        asyncio.run(_client(handler).post_json("/orders", {"a": 1}))
    assert len(calls) == 1


def test_oauth_token_cached_and_refreshed_once_on_401():
    tokens, seen = [], []

    def handler(req):
        if str(req.url) == TOKEN_URL:
            tokens.append(req.content)
            return httpx.Response(200, json={"access_token": f"t{len(tokens)}", "expires_in": 1800})
        seen.append(req.headers["authorization"])
        return httpx.Response(401 if len(seen) == 2 else 200, json={"n": len(seen)})

    async def go():
        client = _client(handler, credentials=CREDS)
        await client.get_json("/a")
        await client.get_json("/b")  # 401 on the cached token -> one refresh, then retried
    asyncio.run(go())
    assert seen == ["Bearer t1", "Bearer t1", "Bearer t2"]
    assert len(tokens) == 2 and b"grant_type=client_credentials" in tokens[0]
    assert "s3cret" not in repr(CREDS)


def test_daily_quota_stops_calls():
    client = _client(lambda req: httpx.Response(200, json={}),
                     quota=DailyQuota(1, track_metrics=False))
    asyncio.run(client.get_json("/x"))
    with pytest.raises(DownstreamQuotaExceeded):
        asyncio.run(client.get_json("/x"))


def test_http_product_repository_maps_the_catalog_contract():
    def handler(req):
        if req.url.path == "/products":
            assert req.url.params["q"] == "mouse" and req.url.params["in_stock_only"] == "true"
            return httpx.Response(200, json={"items": [
                {"sku": "SKU-9001", "name": "Trail Mouse", "category": "accessories", "price": "19.5",
                 "in_stock": True}]})
        if req.url.path == "/products/SKU-9001":
            return httpx.Response(200, json={"sku": "SKU-9001", "name": "Trail Mouse", "category": "accessories",
                                             "price": 19.5, "in_stock": True})
        return httpx.Response(404)

    repo = HttpProductRepository(_client(handler))
    found = asyncio.run(repo.search(ProductQuery("mouse", None, True)))
    assert found[0].sku == "SKU-9001" and found[0].price == 19.5
    assert asyncio.run(repo.get("SKU-9001")).name == "Trail Mouse"
    assert asyncio.run(repo.get("SKU-0000")) is None


def test_http_product_repository_rejects_malformed_items():
    repo = HttpProductRepository(_client(lambda req: httpx.Response(200, json={"items": [{"sku": "x"}]})))
    with pytest.raises(DownstreamUnavailable, match="unexpected product shape"):
        asyncio.run(repo.search(ProductQuery("x")))


@pytest.mark.parametrize("env,match", [
    ({"MCP_CATALOG_API_URL": "http://catalog.internal"}, "must be https"),
    ({"MCP_CATALOG_API_URL": "https://catalog.example.com", "MCP_CATALOG_API_CLIENT_ID": "x"}, "Set all of"),
    ({"MCP_TOOL_DEADLINES": "lookup_order=fast"}, "tool_name=seconds"),
    ({"MCP_TOOL_DEADLINES": "lookup_order=0"}, "greater than 0"),
])
def test_downstream_settings_are_validated(monkeypatch, env, match):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ValueError, match=match):
        Settings()


def test_localhost_catalog_api_may_use_http(monkeypatch):
    monkeypatch.setenv("MCP_CATALOG_API_URL", "http://localhost:9000")
    assert Settings().catalog_api_url == "http://localhost:9000"
