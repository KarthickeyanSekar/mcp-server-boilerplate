import asyncio

import pytest

from mcp_server.application.product_service import ProductService
from mcp_server.domain.errors import ProductNotFound
from mcp_server.domain.models import ProductQuery
from mcp_server.infrastructure.product_repository import InMemoryProductRepository


@pytest.fixture
def service():
    return ProductService(InMemoryProductRepository())


def test_search_paginates(service):
    page = asyncio.run(service.search(ProductQuery("o"), page=1, page_size=2))
    assert len(page.items) == 2 and page.total > 2 and page.has_more


def test_search_filters_in_stock(service):
    page = asyncio.run(service.search(ProductQuery("monitor", in_stock_only=True), 1, 10))
    assert [p.sku for p in page.items] == ["SKU-1007"]


def test_get_missing_raises_domain_error(service):
    with pytest.raises(ProductNotFound):
        asyncio.run(service.get("SKU-0000"))
