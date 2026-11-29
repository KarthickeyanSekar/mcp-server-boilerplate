"""Use cases. Depends only on the domain layer (entities + ports)."""

from __future__ import annotations

from ..domain.errors import ProductNotFound
from ..domain.models import Page, Product, ProductQuery
from ..domain.ports import ProductRepository


class ProductService:
    def __init__(self, repository: ProductRepository):
        self._repo = repository

    async def search(self, query: ProductQuery, page: int, page_size: int) -> Page:
        results = await self._repo.search(query)
        start = (page - 1) * page_size
        return Page(
            items=results[start:start + page_size],
            page=page,
            total=len(results),
            has_more=start + page_size < len(results),
        )

    async def get(self, sku: str) -> Product:
        product = await self._repo.get(sku)
        if product is None:
            raise ProductNotFound(sku)
        return product

    async def ready(self) -> bool:
        return await self._repo.ping()
