import asyncio

import fakeredis
import pytest

from mcp_server.domain.errors import DownstreamUnavailable
from mcp_server.infrastructure.product_repository import ResilientProductRepository
from mcp_server.infrastructure.ratelimit import RedisTokenBucketLimiter
from mcp_server.infrastructure.resilience import CircuitBreaker, CircuitOpenError, call_with_retry


def test_redis_limiter_shared_across_instances():
    server = fakeredis.FakeServer()
    t = [1000.0]
    a = RedisTokenBucketLimiter(fakeredis.FakeAsyncRedis(server=server), "client", 2, clock=lambda: t[0])
    b = RedisTokenBucketLimiter(fakeredis.FakeAsyncRedis(server=server), "client", 2, clock=lambda: t[0])

    async def go():
        return [(await a.check("ip")).allowed, (await b.check("ip")).allowed, (await a.check("ip")).allowed]

    assert asyncio.run(go()) == [True, True, False]  # instance B used the same bucket


def test_redis_limiter_falls_back_when_redis_down():
    class Down:
        def register_script(self, _):
            async def fail(**_):
                raise ConnectionError("redis down")
            return fail

    lim = RedisTokenBucketLimiter(Down(), "client", 1)
    assert asyncio.run(lim.check("ip")).allowed is True


def test_retry_then_success():
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError()
        return "ok"

    assert asyncio.run(call_with_retry(flaky, attempts=3, base_delay_s=0)) == "ok"


def test_circuit_opens_and_half_opens():
    t = [0.0]
    cb = CircuitBreaker(failure_threshold=2, reset_timeout_s=10, clock=lambda: t[0])
    cb.failure(); cb.failure()
    with pytest.raises(CircuitOpenError):
        cb.before()
    t[0] = 11
    assert cb.state == "half_open"
    cb.before()  # trial call allowed


def test_resilient_repo_maps_timeout_to_domain_error():
    class Hang:
        async def get(self, sku):
            await asyncio.sleep(5)

    repo = ResilientProductRepository(Hang(), timeout_s=0.01, attempts=1)
    with pytest.raises(DownstreamUnavailable):
        asyncio.run(repo.get("SKU-1001"))
