"""Redis implementation of the KeyspaceReader port (decision 0007).

The reader issues only read commands; RedisKeyspaceWriter (decision 0012) issues only SET, HSET,
HGET and DEL on one key. Connection and timeout failures become DownstreamUnavailable, so the tool
layer can tell the model to retry.
"""

from __future__ import annotations

import functools

import redis.asyncio as aioredis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from ..domain.errors import DownstreamUnavailable
from . import observability as obs

SIZE_COMMAND = {"string": "strlen", "hash": "hlen", "list": "llen", "set": "scard", "zset": "zcard",
                "stream": "xlen"}


def _redis_call(op: str):
    def wrap(fn):
        @functools.wraps(fn)
        async def inner(self, *args, **kwargs):
            with obs.span(f"downstream.redis.{op}", **{"db.system": "redis", "db.operation": op}):
                try:
                    return await fn(self, *args, **kwargs)
                except (RedisConnectionError, RedisTimeoutError, OSError) as exc:
                    raise DownstreamUnavailable(type(exc).__name__) from exc
        return inner
    return wrap


class RedisKeyspaceReader:
    def __init__(self, client):
        self._c = client

    @property
    def client(self):
        """The connection pool, shared with RedisKeyspaceWriter."""
        return self._c

    @classmethod
    def from_url(cls, url: str, timeout_s: float) -> RedisKeyspaceReader:
        # Lazy: no connection until the first tool call, so a missing Redis never blocks startup.
        return cls(aioredis.from_url(url, socket_timeout=timeout_s, socket_connect_timeout=timeout_s,
                                     decode_responses=False))

    @_redis_call("type")
    async def key_type(self, key: str) -> str:
        t = await self._c.type(key)
        return t.decode() if isinstance(t, bytes) else str(t)

    @_redis_call("ttl")
    async def ttl(self, key: str) -> int:
        return int(await self._c.ttl(key))

    @_redis_call("size")
    async def size(self, key: str, key_type: str) -> int:
        cmd = SIZE_COMMAND.get(key_type)
        return int(await getattr(self._c, cmd)(key)) if cmd else 0

    @_redis_call("get")
    async def get(self, key: str) -> bytes | None:
        return await self._c.get(key)

    @_redis_call("hscan")
    async def hscan(self, key: str, cursor: int, count: int):
        next_cursor, data = await self._c.hscan(key, cursor=cursor, count=count)
        return int(next_cursor), data

    @_redis_call("lrange")
    async def lrange(self, key: str, start: int, stop: int) -> list[bytes]:
        return await self._c.lrange(key, start, stop)

    @_redis_call("xrange")
    async def xrange(self, key: str, start: str, end: str, count: int):
        return await self._c.xrange(key, min=start, max=end, count=count)

    @_redis_call("scan")
    async def scan(self, cursor: int, match: str, count: int):
        next_cursor, keys = await self._c.scan(cursor=cursor, match=match, count=count)
        return int(next_cursor), keys

    async def ping(self) -> bool:
        try:
            with obs.span("downstream.redis.ping", **{"db.system": "redis", "db.operation": "ping"}):
                return bool(await self._c.ping())
        except (RedisConnectionError, RedisTimeoutError, OSError):
            return False

    async def server_version(self) -> str | None:
        """None when unknown: unreachable, or INFO blocked by an ACL or a managed service."""
        try:
            with obs.span("downstream.redis.info", **{"db.system": "redis", "db.operation": "info"}):
                info = await self._c.info("server")
            return str(info.get("redis_version")) if info else None
        except (RedisConnectionError, RedisTimeoutError, ResponseError, OSError):
            return None


class RedisKeyspaceWriter:
    """Single-key writes for KeyspaceWriteService. Shares the reader's connection pool."""

    def __init__(self, client):
        self._c = client

    @_redis_call("set")
    async def set(self, key: str, value: bytes, ttl_s: int | None) -> None:
        await self._c.set(key, value, ex=ttl_s)

    @_redis_call("hset")
    async def hset(self, key: str, field: str, value: bytes) -> None:
        await self._c.hset(key, field, value)

    @_redis_call("hget")
    async def hget(self, key: str, field: str) -> bytes | None:
        return await self._c.hget(key, field)

    @_redis_call("del")
    async def delete(self, key: str) -> int:
        return int(await self._c.delete(key))
