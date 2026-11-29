"""ShortLivedStore adapters for voice jobs and result handles (decision 0013).

Infrastructure layer: never imports application, interface or mcp.
- InMemoryShortLivedStore: one instance only (local dev, tests).
- RedisShortLivedStore: shared across instances; values are JSON with a Redis TTL.
"""

from __future__ import annotations

import json
import logging
import time
from collections import OrderedDict

from ..domain.errors import DownstreamUnavailable

log = logging.getLogger("mcp_server.voice_store")


class InMemoryShortLivedStore:
    def __init__(self, max_entries: int = 10_000, clock=time.monotonic):
        self._data: OrderedDict[str, tuple[float, dict]] = OrderedDict()
        self._max_entries = max_entries
        self._clock = clock

    async def put(self, key: str, value: dict, ttl_s: float) -> None:
        self._data[key] = (self._clock() + ttl_s, value)
        self._data.move_to_end(key)
        while len(self._data) > self._max_entries:  # bounded: oldest entries go first
            self._data.popitem(last=False)

    async def get(self, key: str) -> dict | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        expires, value = entry
        if self._clock() >= expires:
            del self._data[key]
            return None
        return value


class RedisShortLivedStore:
    def __init__(self, client, prefix: str = "mcp:voice:"):
        self._client = client
        self._prefix = prefix

    @classmethod
    def from_url(cls, url: str, timeout_s: float = 0.5) -> RedisShortLivedStore:
        import redis.asyncio as aioredis

        return cls(aioredis.from_url(url, socket_timeout=timeout_s, socket_connect_timeout=timeout_s))

    async def put(self, key: str, value: dict, ttl_s: float) -> None:
        import redis

        try:
            await self._client.set(self._prefix + key, json.dumps(value), px=max(1, int(ttl_s * 1000)))
        except (redis.RedisError, OSError) as exc:
            log.warning("voice store unavailable", extra={"error": type(exc).__name__})
            raise DownstreamUnavailable("voice store unavailable") from exc

    async def get(self, key: str) -> dict | None:
        import redis

        try:
            raw = await self._client.get(self._prefix + key)
        except (redis.RedisError, OSError) as exc:
            log.warning("voice store unavailable", extra={"error": type(exc).__name__})
            raise DownstreamUnavailable("voice store unavailable") from exc
        return json.loads(raw) if raw is not None else None
