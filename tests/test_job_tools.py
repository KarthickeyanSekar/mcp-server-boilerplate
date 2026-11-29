"""Deferred tool calls (decision 0014): any tool can return a job_id; get_job_result reads any job."""

import asyncio

from mcp_server.application.background_jobs import BackgroundJobs
from mcp_server.bootstrap import build_app
from mcp_server.config import Settings
from mcp_server.infrastructure.voice_store import InMemoryShortLivedStore
from mcp_server.interface.job_tools import DeferredJobs

from .test_interface import call, result


async def _slow_lookup(gate: asyncio.Event) -> dict:
    await gate.wait()
    return {"order": "A-1", "status": "shipped"}


def test_any_tool_answers_in_time_or_defers_by_its_own_deadline():
    async def go():
        jobs = BackgroundJobs(InMemoryShortLivedStore(), deadline_s=5, ttl_s=60, max_jobs=5)
        deferred = DeferredJobs(jobs, {"lookup_order": 0.02})
        deferred.register("lookup_order", lambda v: {**v, "decoded": True})
        gate = asyncio.Event()
        gate.set()
        fast = await deferred.run("lookup_order", None, _slow_lookup(gate))
        assert fast.value == {"order": "A-1", "status": "shipped"} and fast.job_id is None
        gate.clear()
        slow = await deferred.run("lookup_order", None, _slow_lookup(gate))  # deadline 0.02 s, not the default 5 s
        assert slow.job_id and slow.value is None
        gate.set()
        await asyncio.sleep(0.01)
        kind, status = await jobs.status("anonymous", slow.job_id)
        assert kind == "lookup_order" and status.status == "done"
        assert deferred.decode(kind, status.value)["decoded"] is True
    asyncio.run(go())


def test_get_job_result_reads_any_tools_job_through_the_server():
    store = InMemoryShortLivedStore()

    async def start() -> str:
        jobs = BackgroundJobs(store, deadline_s=0.01, ttl_s=60, max_jobs=5)
        gate = asyncio.Event()
        outcome = await jobs.run("anonymous", "lookup_order", _slow_lookup(gate))
        gate.set()
        await asyncio.sleep(0.01)
        return outcome.job_id

    job_id = asyncio.run(start())
    out = result(call(build_app(Settings(), voice_store=store), "get_job_result", {"job_id": job_id}))
    data = out["structuredContent"]
    assert data["status"] == "done" and data["tool"] == "lookup_order"
    assert data["result"] == {"order": "A-1", "status": "shipped"}


def test_get_job_result_decodes_find_products_jobs():
    store = InMemoryShortLivedStore()

    async def start() -> str:
        from mcp_server.application.voice_search import VoiceSearchService
        from mcp_server.application.voice_sessions import VoiceSessionService
        from mcp_server.infrastructure.product_repository import InMemoryProductRepository

        class Gated(InMemoryProductRepository):
            gate = asyncio.Event()

            async def search(self, q):
                await self.gate.wait()
                return await super().search(q)

        repo = Gated()
        svc = VoiceSessionService(VoiceSearchService(repo), repo,
                                  BackgroundJobs(store, deadline_s=0.01, ttl_s=60, max_jobs=5), job_timeout_s=5)
        s = await svc.find("anonymous", "monitor")
        repo.gate.set()
        await asyncio.sleep(0.01)
        return s.job_id

    job_id = asyncio.run(start())
    data = result(call(build_app(Settings(), voice_store=store), "get_job_result",
                       {"job_id": job_id}))["structuredContent"]
    assert data["tool"] == "find_products" and data["result"]["items"][0]["sku"] == "SKU-1007"
    assert data["result"]["result_id"].startswith("res_")
