import asyncio
import json

import httpx2 as httpx
import pytest

from mcp_server.bootstrap import build_app
from mcp_server.config import Settings
from mcp_server.infrastructure.ratelimit import TokenBucketLimiter

PROTOCOL = "2026-07-28"
HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json",
           "host": "localhost:8000", "mcp-protocol-version": PROTOCOL}
ENVELOPE = {"io.modelcontextprotocol/protocolVersion": PROTOCOL,
            "io.modelcontextprotocol/clientCapabilities": {}}


def rpc(method, params=None, id_=1):
    """A 2026-07-28 request: per-request _meta envelope, no initialize handshake."""
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": {"_meta": ENVELOPE, **(params or {})}}


def mcp_headers(body):
    """Mcp-Method / Mcp-Name headers are REQUIRED on POSTs in 2026-07-28."""
    if not isinstance(body, dict):
        return {}
    h = {"mcp-method": body.get("method", "")}
    params = body.get("params", {})
    name = params.get("name") or params.get("uri")  # resources/read uses the URI
    if name:
        h["mcp-name"] = name
    return h


@pytest.fixture
def app():
    return build_app(Settings())


async def _post_many(app, requests):
    """Send several (body, headers, raw) requests inside one app lifespan."""
    transport = httpx.ASGITransport(app=app)
    out = []
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as c:
        async with app.app.router.lifespan_context(app.app):
            for body, headers, raw in requests:
                out.append(await c.post("/mcp", content=raw if raw is not None else json.dumps(body),
                                        headers={**HEADERS, **mcp_headers(body), **(headers or {})}))
    return out


async def _post(app, body, headers=None, raw=None):
    return (await _post_many(app, [(body, headers, raw)]))[0]


def call(app, name, args, headers=None):
    return asyncio.run(_post(app, rpc("tools/call", {"name": name, "arguments": args}), headers))


def result(resp):
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


# ---- tools -----------------------------------------------------------------

def test_tools_list_contract(app):
    """Snapshot of the public tool surface: changes here are API changes."""
    tools = result(asyncio.run(_post(app, rpc("tools/list"))))["tools"]
    assert sorted(t["name"] for t in tools) == ["cancel_find", "describe_match", "find_products",
                                                "get_find_result", "get_job_result", "get_product",
                                                "search_products"]
    for t in tools:
        # cancel_find only stops the caller's own background search (decision 0013); no catalog writes.
        assert t["annotations"]["readOnlyHint"] is (t["name"] != "cancel_find")
        assert t["annotations"]["destructiveHint"] is False
        assert t["description"]


def test_search_returns_paginated_items(app):
    r = result(call(app, "search_products", {"query": "monitor"}))
    data = r.get("structuredContent") or json.loads(r["content"][0]["text"])
    assert data["total"] == 2 and len(data["items"]) == 2 and data["has_more"] is False


def test_get_product_unknown_sku_is_actionable_error(app):
    r = result(call(app, "get_product", {"sku": "SKU-9999"}))
    assert r["isError"] is True
    assert "search_products" in r["content"][0]["text"]


def test_invalid_arguments_rejected(app):
    r = result(call(app, "get_product", {"sku": "../etc/passwd"}))
    assert r["isError"] is True


# ---- abuse / transport -----------------------------------------------------

def test_bad_origin_rejected(app):
    resp = call(app, "get_product", {"sku": "SKU-1001"}, {"origin": "http://evil.example"})
    assert resp.status_code in (400, 403)


def test_missing_origin_allowed(app):
    assert call(app, "get_product", {"sku": "SKU-1001"}).status_code == 200


def test_oversized_body_rejected(app):
    big = "x" * (2 * 1024 * 1024)
    resp = asyncio.run(_post(app, None, raw=big))
    assert resp.status_code == 413


def test_malformed_jsonrpc_rejected(app):
    resp = asyncio.run(_post(app, None, raw="{not json"))
    assert resp.status_code >= 400


def test_rate_limit_returns_429(monkeypatch):
    monkeypatch.setenv("MCP_CLIENT_RATE_PER_MIN", "2")
    app = build_app(Settings())

    resps = asyncio.run(_post_many(app, [(rpc("tools/list", id_=i), None, None) for i in range(3)]))
    statuses = [r.status_code for r in resps]
    assert statuses[:2] == [200, 200] and statuses[2] == 429


def test_token_bucket_refills():
    t = [0.0]
    lim = TokenBucketLimiter(60, burst=1, clock=lambda: t[0])
    assert lim.check_sync("a").allowed and not lim.check_sync("a").allowed
    t[0] += 1.0
    assert lim.check_sync("a").allowed


# ---- Phase 2: operations ----------------------------------------------------

def _call_then_get(app, name, args, path):
    """One tool call, then a GET, inside a single app lifespan."""
    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as c:
            async with app.app.router.lifespan_context(app.app):
                req = rpc("tools/call", {"name": name, "arguments": args})
                post = await c.post("/mcp", content=json.dumps(req), headers={**HEADERS, **mcp_headers(req)})
                get = await c.get(path, headers={"host": "localhost:8000"})
                return post, get
    return asyncio.run(go())


def test_metrics_endpoint_exposes_tool_metrics(app):
    _, metrics = _call_then_get(app, "get_product", {"sku": "SKU-1001"}, "/metrics")
    body = metrics.text
    assert "mcp_tool_calls_total" in body and 'tool="get_product"' in body


def test_downstream_outage_returns_retryable_error():
    class Broken:
        async def search(self, q): raise ConnectionError("down")
        async def get(self, sku): raise ConnectionError("down")
        async def ping(self): raise ConnectionError("down")

    app = build_app(Settings(), repository=Broken())
    post, ready = _call_then_get(app, "get_product", {"sku": "SKU-1001"}, "/readyz")
    r = result(post)
    assert r["isError"] is True and "Retry" in r["content"][0]["text"]
    assert ready.status_code == 503


def test_concurrency_limit_returns_503(monkeypatch):
    monkeypatch.setenv("MCP_MAX_CONCURRENCY", "1")
    gate = asyncio.Event()

    class Slow:
        async def search(self, q): return []
        async def get(self, sku):
            await gate.wait()
            return None
        async def ping(self): return True

    app = build_app(Settings(), repository=Slow())

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as c:
            async with app.app.router.lifespan_context(app.app):
                req = rpc("tools/call", {"name": "get_product", "arguments": {"sku": "SKU-1001"}})
                body, hdrs = json.dumps(req), {**HEADERS, **mcp_headers(req)}
                first = asyncio.create_task(c.post("/mcp", content=body, headers=hdrs))
                await asyncio.sleep(0.05)
                second = await c.post("/mcp", content=body, headers=hdrs)
                gate.set()
                await first
                return second

    assert asyncio.run(go()).status_code == 503


# ---- MCP 2026-07-28 conformance --------------------------------------------

def _req(app, method, path="/mcp", **kw):
    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as c:
            async with app.app.router.lifespan_context(app.app):
                return await c.request(method, path, **kw)
    return asyncio.run(go())


def test_server_discover(app):
    r = result(asyncio.run(_post(app, rpc("server/discover"))))
    assert PROTOCOL in r["supportedVersions"]
    assert r["resultType"] == "complete"
    assert r["capabilities"]["tools"]["listChanged"] is False  # no subscriptions stream


def test_tools_list_cache_hints(app):
    r = result(asyncio.run(_post(app, rpc("tools/list"))))
    assert r["cacheScope"] == "public" and r["ttlMs"] == 300000


def test_tools_publish_output_schema_and_structured_content(app):
    tools = result(asyncio.run(_post(app, rpc("tools/list"))))["tools"]
    assert all("outputSchema" in t for t in tools)
    r = result(call(build_app(Settings()), "get_product", {"sku": "SKU-1001"}))
    assert r["structuredContent"]["sku"] == "SKU-1001"
    assert json.loads(r["content"][0]["text"])["sku"] == "SKU-1001"  # serialized copy for older clients


def test_mcp_name_header_mismatch_rejected(app):
    resp = call(app, "get_product", {"sku": "SKU-1001"}, {"mcp-name": "search_products"})
    assert resp.status_code == 400 and resp.json()["error"]["code"] == -32020


def test_protocol_header_envelope_mismatch_rejected(app):
    resp = call(app, "get_product", {"sku": "SKU-1001"}, {"mcp-protocol-version": "2025-11-25"})
    assert resp.status_code == 400 and resp.json()["error"]["code"] == -32020


def test_removed_ping_is_method_not_found(app):
    resp = asyncio.run(_post(app, rpc("ping")))
    assert resp.status_code == 404 and resp.json()["error"]["code"] == -32601


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_get_and_delete_return_405(app, method):
    resp = _req(app, method, headers={"host": "localhost:8000"})
    assert resp.status_code == 405 and resp.headers["allow"] == "POST"


def test_no_session_id_minted(app):
    resp = asyncio.run(_post(app, rpc("tools/list")))
    assert "mcp-session-id" not in resp.headers


def test_legacy_era_client_still_served(app):
    """Dual-era (decision 0005): a 2025-11-25 client without the envelope still works."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    resp = asyncio.run(_post(app, None, headers={"mcp-protocol-version": "2025-11-25"}, raw=json.dumps(body)))
    assert resp.status_code == 200 and resp.json()["result"]["tools"]


def test_tool_schemas_are_strict(app):
    tools = result(asyncio.run(_post(app, rpc("tools/list"))))["tools"]
    for t in tools:
        assert t["inputSchema"]["additionalProperties"] is False, t["name"]
    schemas = {t["name"]: t["inputSchema"] for t in tools}
    assert schemas["get_product"]["required"] == ["sku"]
    assert sorted(schemas["search_products"]["properties"]) == [
        "category", "in_stock_only", "page", "page_size", "query"]


def test_unknown_argument_rejected(app):
    r = result(call(app, "get_product", {"sku": "SKU-1001", "bogus": 1}))
    assert r["isError"] is True
    text = r["content"][0]["text"]
    assert "unexpected argument(s) bogus" in text and "Allowed: sku" in text


def test_validation_error_is_clean_and_does_not_echo_input(app):
    r = result(call(app, "get_product", {"sku": "../etc/passwd"}))
    text = r["content"][0]["text"]
    assert r["isError"] is True
    assert text.startswith("Invalid arguments for get_product: sku:")
    assert "../etc/passwd" not in text
    assert "validation error for" not in text and "errors.pydantic.dev" not in text


def test_missing_required_argument_names_the_field(app):
    r = result(call(app, "search_products", {}))
    assert r["isError"] is True and "query: Field required" in r["content"][0]["text"]
