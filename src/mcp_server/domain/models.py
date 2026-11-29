"""Domain entities and value objects. Pure Python: no framework or I/O imports."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    category: str
    price: float
    in_stock: bool


@dataclass(frozen=True)
class ProductQuery:
    text: str
    category: str | None = None
    in_stock_only: bool = False


@dataclass(frozen=True)
class Page:
    items: list[Product] = field(default_factory=list)
    page: int = 1
    total: int = 0
    has_more: bool = False
