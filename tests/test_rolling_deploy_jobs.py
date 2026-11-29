"""Rolling deploys with background jobs in flight (decision 0013): no job is left "pending" forever.

deploy/vm/deploy.sh stops old replicas with SIGTERM; Uvicorn drains HTTP requests but not background
jobs. Drain finishes or fails them at shutdown, and a lease covers replicas that die without one.
"""

import asyncio

import fakeredis

from mcp_server.application.background_jobs import BackgroundJobs
from mcp_server.bootstrap import build_app
from mcp_server.config import Settings
from mcp_server.infrastructure.product_repository import InMemoryProductRepository
from mcp_server.infrastructure.voice_store import InMemoryShortLivedStore, RedisShortLivedStore

from .test_interface import call, result


def _pair(clock=None):
    """Two replicas sharing one Redis, like the VM's blue and green containers."""
    server = fakeredis.FakeServer()
    kw = {"clock": clock} if clock else {}
    def make() -> BackgroundJobs:
        return BackgroundJobs(RedisShortLivedStore(fakeredis.FakeAsyncRedis(server=server)), deadline_s=0.01,
                              ttl_s=300, max_jobs=10, job_timeout_s=30, **kw)

    return make(), make()


async def _forever() -> dict:
    await asyncio.sleep(3600)
    return {}


def test_crashed_replica_job_reads_as_failed_after_its_lease():
    now = [1000.0]

    async def go():
        old, new = _pair(clock=lambda: now[0])
        job_id = (await old.run("alice", "find_products", _forever())).job_id
        for task in list(old._tasks.values()):  # killed: no drain, no final write
            task.cancel()
        assert (await new.check("alice", "find_products", job_id)).status == "pending"  # lease still running
        now[0] += 36  # job timeout 30 s + 5 s grace
        assert (await new.check("alice", "find_products", job_id)).status == "failed"
    asyncio.run(go())


def test_drain_lets_fast_jobs_finish_and_fails_the_rest_at_once():
    async def go():
        old, new = _pair()
        gate = asyncio.Event()

        async def finishes_soon() -> dict:
            await gate.wait()
            return {"ok": True}

        quick = (await old.run("alice", "lookup", finishes_soon())).job_id
        stuck = (await old.run("alice", "lookup", _forever())).job_id
        asyncio.get_running_loop().call_later(0.02, gate.set)
        assert await old.drain(timeout_s=0.2) == 1
        assert (await new.check("alice", "lookup", quick)).status == "done"
        assert (await new.check("alice", "lookup", stuck)).status == "failed"  # no waiting for the lease
    asyncio.run(go())


class _SlowRepository(InMemoryProductRepository):
    async def search(self, query):
        await asyncio.sleep(5)
        return await super().search(query)


def test_server_shutdown_fails_in_flight_jobs_for_the_next_replica(monkeypatch):
    monkeypatch.setenv("MCP_VOICE_DEADLINE_S", "0.01")
    monkeypatch.setenv("MCP_JOB_DRAIN_S", "0.05")
    store = InMemoryShortLivedStore()  # shared, like one Redis behind both replicas
    old = build_app(Settings(), repository=_SlowRepository(), voice_store=store)
    started = result(call(old, "find_products", {"utterance": "monitor"}))["structuredContent"]
    assert started["job_id"]  # the call returns at once; leaving the lifespan is the SIGTERM
    new = build_app(Settings(), voice_store=store)
    data = result(call(new, "get_find_result", {"job_id": started["job_id"]}))["structuredContent"]
    assert data["timed_out"] and data["job_id"] is None and "try again" in data["speak"]
