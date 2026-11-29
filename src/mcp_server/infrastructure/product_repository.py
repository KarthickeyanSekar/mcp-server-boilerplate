"""ProductRepository implementations.

- InMemoryProductRepository: sample data. Replace with a DB/API-backed repository.
- ResilientProductRepository: decorator adding timeout, retries and a circuit breaker
  to any repository, so every real data source gets the same protection.
"""

from __future__ import annotations

import asyncio

from ..domain.errors import DownstreamUnavailable
from ..domain.models import Product, ProductQuery
from ..domain.ports import ProductRepository
from . import observability as obs
from .resilience import CircuitBreaker, CircuitOpenError, call_with_retry

_SAMPLE = [
    Product("SKU-1001", "Wireless Mouse", "accessories", 24.99, True),
    Product("SKU-1002", "Mechanical Keyboard", "accessories", 89.00, True),
    Product("SKU-1003", "27in 4K Monitor", "displays", 329.00, False),
    Product("SKU-1004", "USB-C Dock", "accessories", 149.50, True),
    Product("SKU-1005", "Noise-Cancelling Headset", "audio", 199.00, True),
    Product("SKU-1006", "Webcam 1080p", "video", 59.90, True),
    Product("SKU-1007", "34in Ultrawide Monitor", "displays", 499.00, True),
    Product("SKU-1008", "Bluetooth Speaker", "audio", 79.00, False),
]

CATEGORIES = sorted({p.category for p in _SAMPLE})


class InMemoryProductRepository:
    def __init__(self, products: list[Product] | None = None):
        self._products = list(products if products is not None else _SAMPLE)

    async def search(self, query: ProductQuery) -> list[Product]:
        text = query.text.lower()
        return [
            p for p in self._products
            if text in p.name.lower()
            and (query.category is None or p.category == query.category)
            and (not query.in_stock_only or p.in_stock)
        ]

    async def get(self, sku: str) -> Product | None:
        return next((p for p in self._products if p.sku == sku), None)

    async def ping(self) -> bool:
        return True


class ResilientProductRepository:
    def __init__(self, inner: ProductRepository, timeout_s: float, breaker: CircuitBreaker | None = None,
                 attempts: int = 3):
        self._inner = inner
        self._timeout_s = timeout_s
        self._breaker = breaker or CircuitBreaker()
        self._attempts = attempts

    async def _call(self, make_coro):
        async def once():
            return await asyncio.wait_for(make_coro(), timeout=self._timeout_s)

        try:
            return await call_with_retry(once, attempts=self._attempts, breaker=self._breaker)
        except (asyncio.TimeoutError, ConnectionError, CircuitOpenError) as exc:
            raise DownstreamUnavailable(str(exc) or type(exc).__name__) from exc
        finally:
            obs.CIRCUIT_OPEN.set(1 if self._breaker.state == "open" else 0)

    async def search(self, query: ProductQuery) -> list[Product]:
        with obs.span("downstream.search", **{"downstream.operation": "search"}):
            return await self._call(lambda: self._inner.search(query))

    async def get(self, sku: str) -> Product | None:
        with obs.span("downstream.get", **{"downstream.operation": "get"}):
            return await self._call(lambda: self._inner.get(sku))

    async def ping(self) -> bool:
        # Readiness should reflect reality: one attempt, no retries.
        return await asyncio.wait_for(self._inner.ping(), timeout=self._timeout_s)
