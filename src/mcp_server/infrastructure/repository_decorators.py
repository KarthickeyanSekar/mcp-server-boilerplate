"""Repository decorators added in Phase 3. Each wraps any ProductRepository.

Wiring order (bootstrap): Caching -> Budgeted -> Resilient -> real repository,
so cache hits never spend quota and retries count as one budgeted call.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime

from ..domain.errors import QuotaExceeded
from ..domain.models import Product, ProductQuery
from ..domain.ports import ProductRepository
from . import observability as obs


class TTLCache:
    """Small thread-safe LRU cache with per-entry expiry."""

    def __init__(self, ttl_s: float, max_entries: int, clock=time.monotonic):
        self.ttl_s = ttl_s
        self.max_entries = max_entries
        self._clock = clock
        self._data: OrderedDict = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            hit = self._data.get(key)
            if hit is None:
                return None
            expires, value = hit
            if expires < self._clock():
                del self._data[key]
                return None
            self._data.move_to_end(key)
            return value

    def put(self, key, value):
        with self._lock:
            self._data[key] = (self._clock() + self.ttl_s, value)
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)


_MISS = object()


class CachingProductRepository:
    """Caches read-only results for a short TTL. Not-found results are cached too."""

    def __init__(self, inner: ProductRepository, cache: TTLCache):
        self._inner = inner
        self._cache = cache

    async def _cached(self, key, load):
        value = self._cache.get(key)
        if value is not None:
            obs.CACHE_EVENTS.labels("hit").inc()
            return None if value is _MISS else value
        obs.CACHE_EVENTS.labels("miss").inc()
        result = await load()
        self._cache.put(key, _MISS if result is None else result)
        return result

    async def search(self, query: ProductQuery) -> list[Product]:
        return await self._cached(("search", query), lambda: self._inner.search(query))

    async def get(self, sku: str) -> Product | None:
        return await self._cached(("get", sku), lambda: self._inner.get(sku))

    async def ping(self) -> bool:
        return await self._inner.ping()  # never cached: readiness must be live


class DailyQuota:
    """Counts calls per UTC day. In-process; swap for Redis INCR when the downstream is
    shared and billed across instances."""

    def __init__(self, limit: int, today=lambda: datetime.now(UTC).date(), track_metrics: bool = True):
        self.limit = limit
        # The quota gauges describe the catalog downstream; other downstreams (DownstreamHttpClient) count separately.
        self._track = track_metrics
        if track_metrics:
            obs.QUOTA_LIMIT.set(limit)
        self._today = today
        self._day = None
        self._used = 0
        self._lock = threading.Lock()

    def take(self) -> bool:
        with self._lock:
            day = self._today()
            if day != self._day:
                self._day, self._used = day, 0
            if self._used >= self.limit:
                return False
            self._used += 1
            if self._track:
                obs.QUOTA_USED.set(self._used)
            return True


class BudgetedProductRepository:
    def __init__(self, inner: ProductRepository, quota: DailyQuota):
        self._inner = inner
        self._quota = quota

    def _spend(self):
        if not self._quota.take():
            obs.QUOTA_REJECTED.inc()
            raise QuotaExceeded()

    async def search(self, query: ProductQuery) -> list[Product]:
        self._spend()
        return await self._inner.search(query)

    async def get(self, sku: str) -> Product | None:
        self._spend()
        return await self._inner.get(sku)

    async def ping(self) -> bool:
        return await self._inner.ping()
