"""Voice follow-ups (decision 0013): background jobs for slow searches, result handles, owner binding."""

import asyncio

import fakeredis
import pytest

from mcp_server.application.background_jobs import BackgroundJobs
from mcp_server.application.voice_search import VoiceSearchService
from mcp_server.application.voice_sessions import CANCELLED, STILL_LOOKING, VoiceSessionService
from mcp_server.bootstrap import build_app
from mcp_server.config import Settings
from mcp_server.domain.errors import ChoiceOutOfRange, VoiceJobNotFound, VoiceResultNotFound
from mcp_server.infrastructure.product_repository import InMemoryProductRepository
from mcp_server.infrastructure.voice_store import InMemoryShortLivedStore, RedisShortLivedStore

from .test_interface import call, result


class _GatedRepository(InMemoryProductRepository):
    """search() waits until the test opens the gate, so a search is slow on demand."""

    def __init__(self):
        super().__init__()
        self.gate = asyncio.Event()

    async def search(self, query):
        await self.gate.wait()
        return await super().search(query)


def _service(repo=None, store=None, max_jobs=10, ttl_s=60.0):
    repo = repo or InMemoryProductRepository()
    jobs = BackgroundJobs(store or InMemoryShortLivedStore(), deadline_s=0.05, ttl_s=ttl_s, max_jobs=max_jobs)
    svc = VoiceSessionService(VoiceSearchService(repo), repo, jobs, job_timeout_s=5)
    svc.cancel = jobs.cancel  # cancel_find goes straight to the shared job runner
    return svc


def test_fast_answer_carries_result_id_for_follow_ups():
    async def go():
        svc = _service()
        s = await svc.find("alice", "monitor")
        assert s.result_id and s.job_id is None and len(s.result.matches) == 2
        detail = await svc.describe("alice", s.result_id, 2)
        assert detail.product.sku == s.result.matches[1].product.sku
        assert detail.speak.startswith(f"The {detail.product.name} is in displays")
        with pytest.raises(ChoiceOutOfRange, match="from 1 to 2"):
            await svc.describe("alice", s.result_id, 3)
    asyncio.run(go())


def test_clarification_has_no_result_id():
    s = asyncio.run(_service().find("alice", "um please"))
    assert s.result.needs_clarification and s.result_id is None


def test_results_and_jobs_belong_to_their_owner():
    async def go():
        repo = _GatedRepository()
        svc = _service(repo)
        repo.gate.set()
        s = await svc.find("alice", "monitor")
        with pytest.raises(VoiceResultNotFound):
            await svc.describe("bob", s.result_id, 1)
        repo.gate.clear()
        slow = await svc.find("alice", "monitor")
        with pytest.raises(VoiceJobNotFound):
            await svc.check("bob", slow.job_id)
        with pytest.raises(VoiceJobNotFound):
            await svc.cancel("bob", slow.job_id)
        repo.gate.set()
    asyncio.run(go())


def test_slow_search_becomes_a_job_and_finishes_in_the_background():
    async def go():
        repo = _GatedRepository()
        svc = _service(repo)
        s = await svc.find("alice", "wireless mouse")
        assert s.job_id and s.result.timed_out and s.result.speak == STILL_LOOKING
        pending = await svc.check("alice", s.job_id)
        assert pending.job_id == s.job_id and pending.result.timed_out
        repo.gate.set()
        await asyncio.sleep(0.01)
        done = await svc.check("alice", s.job_id)
        assert done.job_id is None and not done.result.timed_out
        assert done.result.matches[0].product.sku == "SKU-1001" and done.result_id
        assert (await svc.describe("alice", done.result_id, 1)).product.sku == "SKU-1001"
        assert await svc.cancel("alice", s.job_id) is False  # already finished
    asyncio.run(go())


def test_cancel_stops_the_search():
    async def go():
        repo = _GatedRepository()
        svc = _service(repo)
        s = await svc.find("alice", "monitor")
        assert await svc.cancel("alice", s.job_id) is True
        repo.gate.set()
        await asyncio.sleep(0.01)
        after = await svc.check("alice", s.job_id)
        assert after.result.speak == CANCELLED and not after.result.matches
    asyncio.run(go())


def test_too_many_slow_searches_fall_back_to_a_retry_offer():
    async def go():
        repo = _GatedRepository()
        svc = _service(repo, max_jobs=1)
        assert (await svc.find("alice", "monitor")).job_id
        second = await svc.find("alice", "mouse")
        assert second.job_id is None and second.result.timed_out and "try again" in second.result.speak
        repo.gate.set()
    asyncio.run(go())


def test_in_memory_store_expires_and_stays_bounded():
    async def go():
        now = [0.0]
        store = InMemoryShortLivedStore(max_entries=2, clock=lambda: now[0])
        await store.put("a", {"v": 1}, ttl_s=10)
        now[0] = 11
        assert await store.get("a") is None
        for k in ("b", "c", "d"):
            await store.put(k, {"v": k}, ttl_s=10)
        assert await store.get("b") is None and await store.get("d") == {"v": "d"}
    asyncio.run(go())


def test_redis_store_round_trips_with_ttl_and_prefix():
    async def go():
        client = fakeredis.FakeAsyncRedis()
        store = RedisShortLivedStore(client)
        await store.put("job:x", {"owner": "alice", "status": "pending"}, ttl_s=30)
        assert await store.get("job:x") == {"owner": "alice", "status": "pending"}
        assert 0 < await client.pttl("mcp:voice:job:x") <= 30_000
        assert await store.get("job:missing") is None
    asyncio.run(go())


def test_job_started_on_one_instance_is_answered_by_another():
    async def go():
        server = fakeredis.FakeServer()
        repo = _GatedRepository()
        first = _service(repo, RedisShortLivedStore(fakeredis.FakeAsyncRedis(server=server)))
        second = _service(repo, RedisShortLivedStore(fakeredis.FakeAsyncRedis(server=server)))
        s = await first.find("alice", "headset")
        repo.gate.set()
        await asyncio.sleep(0.01)
        done = await second.check("alice", s.job_id)
        assert done.result.matches[0].product.sku == "SKU-1005"
    asyncio.run(go())


def test_tools_end_to_end_find_then_describe_and_unknown_job():
    store = InMemoryShortLivedStore()  # shared, like two replicas behind one Redis
    found = result(call(build_app(Settings(), voice_store=store), "find_products",
                        {"utterance": "a mouse under twenty five dollars"}))["structuredContent"]
    assert found["result_id"].startswith("res_") and found["job_id"] is None
    picked = result(call(build_app(Settings(), voice_store=store), "describe_match",
                         {"result_id": found["result_id"], "choice": 1}))
    assert picked["structuredContent"]["item"]["sku"] == "SKU-1001"
    missing = result(call(build_app(Settings(), voice_store=store), "get_find_result",
                          {"job_id": "job_AbCdEfGhIjKlMnOp"}))
    assert missing["isError"] and "Start the search again" in missing["content"][0]["text"]


@pytest.mark.parametrize("name", ["MCP_VOICE_RESULT_TTL_S", "MCP_VOICE_JOB_TIMEOUT_S", "MCP_VOICE_MAX_JOBS"])
def test_voice_follow_up_settings_must_be_positive(monkeypatch, name):
    monkeypatch.setenv(name, "0")
    with pytest.raises(ValueError, match=name):
        Settings()


class _FailingRepository(_GatedRepository):
    async def search(self, query):
        await self.gate.wait()
        from mcp_server.domain.errors import DownstreamUnavailable
        raise DownstreamUnavailable("catalog down")


def test_background_search_failure_is_spoken_not_left_pending():
    async def go():
        repo = _FailingRepository()
        svc = _service(repo)
        s = await svc.find("alice", "monitor")
        repo.gate.set()
        await asyncio.sleep(0.01)
        done = await svc.check("alice", s.job_id)
        assert done.job_id is None and done.result.timed_out and "try again" in done.result.speak
    asyncio.run(go())
