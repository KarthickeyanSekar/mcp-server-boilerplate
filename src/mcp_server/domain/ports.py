"""Ports: interfaces the application needs. Infrastructure provides the implementations."""

from __future__ import annotations

from typing import Protocol

from .models import Product, ProductQuery


class ProductRepository(Protocol):
    async def search(self, query: ProductQuery) -> list[Product]: ...

    async def get(self, sku: str) -> Product | None: ...

    async def ping(self) -> bool: ...


class ShortLivedStore(Protocol):
    """Small JSON-like values that expire on their own: voice jobs and result handles
    (decision 0013). Shared across instances when backed by Redis."""

    async def put(self, key: str, value: dict, ttl_s: float) -> None: ...

    async def get(self, key: str) -> dict | None: ...


class RateLimiter(Protocol):
    async def check(self, key: str): ...
