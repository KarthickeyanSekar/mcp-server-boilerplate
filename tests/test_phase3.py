import asyncio
import datetime as dt
import json

import pytest

from mcp_server.bootstrap import build_app
from mcp_server.config import Settings
from mcp_server.domain.errors import QuotaExceeded
from mcp_server.domain.models import ProductQuery
from mcp_server.infrastructure.product_repository import InMemoryProductRepository
from mcp_server.infrastructure.repository_decorators import (
    BudgetedProductRepository,
    CachingProductRepository,
    DailyQuota,
    TTLCache,
)
from tests.test_interface import _post_many, result, rpc


class Counting(InMemoryProductRepository):
    def __init__(self):
        super().__init__()
        self.calls = 0

    async def get(self, sku):
        self.calls += 1
        return await super().get(sku)


def test_cache_serves_repeat_reads_and_expires():
    t = [0.0]
    inner = Counting()
    repo = CachingProductRepository(inner, TTLCache(ttl_s=10, max_entries=10, clock=lambda: t[0]))

    async def go():
        await repo.get("SKU-1001"); await repo.get("SKU-1001")
        t[0] = 11
        await repo.get("SKU-1001")

    asyncio.run(go())
    assert inner.calls == 2  # second call was a hit; third came after expiry


def test_cache_remembers_not_found():
    inner = Counting()
    repo = CachingProductRepository(inner, TTLCache(10, 10))
    assert asyncio.run(repo.get("SKU-0000")) is None and asyncio.run(repo.get("SKU-0000")) is None
    assert inner.calls == 1


def test_cache_evicts_oldest_beyond_max_entries():
    cache = TTLCache(ttl_s=60, max_entries=2)
    cache.put("a", 1); cache.put("b", 2); cache.put("c", 3)
    assert cache.get("a") is None and cache.get("c") == 3


def test_daily_quota_blocks_then_resets_next_day():
    day = [dt.date(2026, 11, 29)]
    quota = DailyQuota(2, today=lambda: day[0])
    repo = BudgetedProductRepository(InMemoryProductRepository(), quota)

    async def go():
        await repo.search(ProductQuery("o")); await repo.search(ProductQuery("o"))
        with pytest.raises(QuotaExceeded):
            await repo.search(ProductQuery("o"))
        day[0] = dt.date(2026, 11, 30)
        return await repo.search(ProductQuery("o"))

    assert asyncio.run(go())


def test_quota_exhausted_is_actionable_tool_error(monkeypatch):
    monkeypatch.setenv("MCP_DOWNSTREAM_DAILY_QUOTA", "1")
    monkeypatch.setenv("MCP_CACHE_TTL_S", "0")
    app = build_app(Settings())
    reqs = [(rpc("tools/call", {"name": "get_product", "arguments": {"sku": "SKU-1001"}}, id_=i), None, None)
            for i in range(2)]
    first, second = asyncio.run(_post_many(app, reqs))
    assert result(first)["isError"] is False
    r = result(second)
    assert r["isError"] is True and "00:00 UTC" in r["content"][0]["text"]


def test_per_tool_rate_limit(monkeypatch):
    monkeypatch.setenv("MCP_TOOL_RATE_LIMITS", "get_product=2")
    monkeypatch.setenv("MCP_LOOP_MAX_REPEATS_PER_MIN", "0")
    app = build_app(Settings())
    reqs = [(rpc("tools/call", {"name": "get_product", "arguments": {"sku": f"SKU-100{i + 1}"}}, id_=i), None, None)
            for i in range(3)]
    reqs.append((rpc("tools/call", {"name": "search_products", "arguments": {"query": "o"}}, id_=9), None, None))
    statuses = [r.status_code for r in asyncio.run(_post_many(app, reqs))]
    assert statuses == [200, 200, 429, 200]  # other tools unaffected


def test_runaway_loop_detected(monkeypatch):
    monkeypatch.setenv("MCP_LOOP_MAX_REPEATS_PER_MIN", "3")
    app = build_app(Settings())
    same = rpc("tools/call", {"name": "get_product", "arguments": {"sku": "SKU-1001"}})
    different = rpc("tools/call", {"name": "get_product", "arguments": {"sku": "SKU-1002"}})
    resps = asyncio.run(_post_many(app, [(same, None, None)] * 4 + [(different, None, None)]))
    statuses = [r.status_code for r in resps]
    assert statuses == [200, 200, 200, 429, 200]
    assert "identical tool call" in resps[3].json()["error"]


# ---- request ID correlation ---------------------------------------------------

import logging  # noqa: E402

from mcp_server.infrastructure.logging_setup import JsonFormatter  # noqa: E402


def _logged(caplog, app, headers):
    caplog.set_level(logging.INFO)
    req = rpc("tools/call", {"name": "get_product", "arguments": {"sku": "SKU-1001"}})
    resp = asyncio.run(_post_many(app, [(req, headers, None)]))[0]
    fmt = JsonFormatter()
    lines = [json.loads(fmt.format(r)) for r in caplog.records if r.name.startswith("mcp_server")]
    return resp, lines


def test_caller_request_id_is_reused_and_reaches_tool_logs(caplog):
    resp, lines = _logged(caplog, build_app(Settings()), {"x-request-id": "client-abc-12345"})
    assert resp.headers["x-request-id"] == "client-abc-12345"
    tool_line = next(l for l in lines if l["msg"] == "tool_call")
    access_line = next(l for l in lines if l["msg"] == "request")
    assert tool_line["request_id"] == access_line["request_id"] == "client-abc-12345"


def test_unsafe_request_id_is_replaced(caplog):
    resp, _ = _logged(caplog, build_app(Settings()), {"x-request-id": "bad id\twith spaces"})
    assert resp.headers["x-request-id"] != "bad id\twith spaces" and len(resp.headers["x-request-id"]) == 32
