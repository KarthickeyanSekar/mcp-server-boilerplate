"""Token-bucket rate limiting.

- InMemory: correct for one instance (local dev, tests).
- Redis: shared across instances (Phase 2). Atomic via a Lua script.

If Redis is unreachable, the Redis limiter falls back to a local bucket so an
outage degrades limits to per-instance instead of taking the server down.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

log = logging.getLogger("mcp_server.ratelimit")


@dataclass
class Decision:
    allowed: bool
    retry_after_s: int = 0


def _retry_after(tokens: float, rate: float) -> int:
    wait = (1 - tokens) / rate if rate else 60
    return max(1, int(wait + 0.999))


class TokenBucketLimiter:
    def __init__(self, rate_per_min: int, burst: int | None = None, clock=time.monotonic):
        self.rate = rate_per_min / 60.0
        self.capacity = float(burst if burst is not None else rate_per_min)
        self._clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    async def check(self, key: str) -> Decision:
        return self.check_sync(key)

    def check_sync(self, key: str) -> Decision:
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.get(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            if tokens >= 1:
                self._buckets[key] = (tokens - 1, now)
                return Decision(True)
            self._buckets[key] = (tokens, now)
            return Decision(False, _retry_after(tokens, self.rate))


_LUA = """
local key = KEYS[1]
local rate = tonumber(ARGV[1])
local capacity = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local b = redis.call('HMGET', key, 't', 'ts')
local tokens = tonumber(b[1]) or capacity
local ts = tonumber(b[2]) or now
tokens = math.min(capacity, tokens + (now - ts) * rate)
local allowed = 0
if tokens >= 1 then tokens = tokens - 1; allowed = 1 end
redis.call('HSET', key, 't', tokens, 'ts', now)
redis.call('EXPIRE', key, math.ceil(capacity / rate) + 60)
return {allowed, tostring(tokens)}
"""


class RedisTokenBucketLimiter:
    def __init__(self, redis_client, name: str, rate_per_min: int, burst: int | None = None, clock=time.time):
        self.redis = redis_client
        self.name = name
        self.rate = rate_per_min / 60.0
        self.capacity = float(burst if burst is not None else rate_per_min)
        self._clock = clock
        self._script = redis_client.register_script(_LUA)
        self._fallback = TokenBucketLimiter(rate_per_min, burst)

    async def check(self, key: str) -> Decision:
        try:
            allowed, tokens = await self._script(
                keys=[f"rl:{self.name}:{key}"], args=[self.rate, self.capacity, self._clock()]
            )
            if int(allowed):
                return Decision(True)
            return Decision(False, _retry_after(float(tokens), self.rate))
        except Exception as exc:  # Redis down: degrade to local limits
            log.warning("redis rate limiter unavailable, using local fallback", extra={"error": type(exc).__name__})
            return self._fallback.check_sync(key)


def build_limiters(settings) -> tuple:
    """Return (global_limiter, client_limiter) using Redis when MCP_REDIS_URL is set."""
    if settings.redis_url:
        import redis.asyncio as aioredis

        client = aioredis.from_url(settings.redis_url, socket_timeout=0.2, socket_connect_timeout=0.2)
        return (
            RedisTokenBucketLimiter(client, "global", settings.global_rate_per_min),
            RedisTokenBucketLimiter(client, "client", settings.client_rate_per_min),
        )
    return TokenBucketLimiter(settings.global_rate_per_min), TokenBucketLimiter(settings.client_rate_per_min)
