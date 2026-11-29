"""ProductRepository over HTTP: the example adapter for a real catalog API (decision 0014).

Infrastructure layer. Set MCP_CATALOG_API_URL to use it instead of the sample data. It expects a small
JSON API; adapt `_product` and the paths to your catalog's real contract:

    GET /products?q=<text>&category=<c>&in_stock_only=true  -> {"items": [{sku, name, category, price, in_stock}]}
    GET /products/<sku>                                      -> {sku, name, category, price, in_stock} or 404
    GET /health                                              -> any 2xx

Timeouts, retries, the circuit breaker, tokens and error mapping come from DownstreamHttpClient.
"""

from __future__ import annotations

from urllib.parse import quote

from ..domain.errors import DownstreamUnavailable
from ..domain.models import Product, ProductQuery
from .http_downstream import DownstreamHttpClient

MAX_ITEMS = 200  # never trust a downstream to bound its own output


def _product(item: dict) -> Product:
    try:
        return Product(sku=str(item["sku"]), name=str(item["name"]), category=str(item["category"]),
                       price=float(item["price"]), in_stock=bool(item["in_stock"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise DownstreamUnavailable("catalog-api: unexpected product shape") from exc


class HttpProductRepository:
    def __init__(self, client: DownstreamHttpClient):
        self._client = client

    async def search(self, query: ProductQuery) -> list[Product]:
        params: dict = {"q": query.text}
        if query.category:
            params["category"] = query.category
        if query.in_stock_only:
            params["in_stock_only"] = "true"
        body = await self._client.get_json("/products", params) or {}
        return [_product(i) for i in (body.get("items") or [])[:MAX_ITEMS]]

    async def get(self, sku: str) -> Product | None:
        body = await self._client.get_json(f"/products/{quote(sku, safe='')}")
        return _product(body) if body else None

    async def ping(self) -> bool:
        await self._client.get_json("/health")
        return True
