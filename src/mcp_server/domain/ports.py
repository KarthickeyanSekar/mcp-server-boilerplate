"""Ports: interfaces the application needs. Infrastructure provides the implementations."""

from __future__ import annotations

from typing import Protocol

from .models import Product, ProductQuery


class ProductRepository(Protocol):
    async def search(self, query: ProductQuery) -> list[Product]: ...

    async def get(self, sku: str) -> Product | None: ...

    async def ping(self) -> bool: ...


class RateLimiter(Protocol):
    async def check(self, key: str): ...
