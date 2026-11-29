"""Composition root: the only module that knows every layer and wires them together."""

from __future__ import annotations

from mcp.server.caching import CACHEABLE_METHODS, CacheHint
from mcp.server.transport_security import TransportSecuritySettings

from . import __version__
from .application.product_service import ProductService
from .config import Settings
from .domain.ports import ProductRepository
from .infrastructure.logging_setup import configure as configure_logging
from .infrastructure.observability import setup_tracing
from .infrastructure.product_repository import (
    CATEGORIES,
    InMemoryProductRepository,
    ResilientProductRepository,
)
from .infrastructure.repository_decorators import (
    BudgetedProductRepository,
    CachingProductRepository,
    DailyQuota,
    TTLCache,
)
from .interface.http_middleware import GuardMiddleware
from .application.voice_search import VoiceSearchService
from .interface.mcp_tools import register_ops_routes, register_tools
from .interface.strict_server import StrictMCPServer
from .interface.prompts_resources import register_catalog_extras, register_redis_extras
from .interface.redis_tools import REDIS_TOOLS, register_redis_tools
from .application.keyspace_service import KeyspaceService
from .infrastructure.redis_keyspace import RedisKeyspaceReader

VERSION = __version__

# MCP 2026-07-28: list/discover results carry ttlMs + cacheScope. The tool list is static
# and identical for every caller (no auth), so clients may cache it and share it.
CACHE_HINTS = {method: CacheHint(ttl_ms=5 * 60 * 1000, scope="public") for method in CACHEABLE_METHODS}


def build_app(settings: Settings | None = None, repository: ProductRepository | None = None, limiters=None,
              keyspace_reader=None):
    settings = settings or Settings()
    repo: ProductRepository = ResilientProductRepository(
        repository or InMemoryProductRepository(), settings.downstream_timeout_s
    )
    if settings.downstream_daily_quota > 0:
        repo = BudgetedProductRepository(repo, DailyQuota(settings.downstream_daily_quota))
    if settings.cache_ttl_s > 0:
        repo = CachingProductRepository(repo, TTLCache(settings.cache_ttl_s, settings.cache_max_entries))
    service = ProductService(repo)

    mcp = StrictMCPServer(
        name="product-catalog",
        version=settings.service_version,
        instructions="Read-only product catalog. Use search_products to find items, get_product for one SKU. "
                     "In voice conversations use find_products and read its `speak` field aloud.",
        log_level=settings.log_level,  # type: ignore[arg-type]
        cache_hints=CACHE_HINTS,
        # Stateless, static tool list: no subscriptions/listen stream, so listChanged is false.
        subscriptions=False,
    )
    voice = VoiceSearchService(repo) if settings.voice_tools_enabled else None
    register_tools(mcp, service, CATEGORIES, settings.max_output_chars, voice)
    register_catalog_extras(mcp, CATEGORIES)
    rt = settings.redis_tools
    if rt.enabled:
        reader = keyspace_reader or RedisKeyspaceReader.from_url(rt.url, settings.downstream_timeout_s)
        keyspace = KeyspaceService(reader, mode=rt.mode, key_prefix=rt.key_prefix, max_results=rt.max_results,
                                   max_value_chars=settings.max_output_chars, tools=REDIS_TOOLS)
        register_redis_tools(mcp, keyspace)
        register_redis_extras(mcp, keyspace)
    register_ops_routes(mcp, service, settings.service_version, settings.build_id)

    app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        max_request_body_size=settings.max_body_bytes,
        host=settings.host,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.allowed_hosts,
            allowed_origins=settings.allowed_origins,
        ),
    )
    return GuardMiddleware(app, settings, limiters)


def main() -> None:
    import uvicorn

    settings = Settings()
    configure_logging(settings.log_level)
    setup_tracing(settings.service_version)
    uvicorn.run(build_app(settings), host=settings.host, port=settings.port,
                timeout_graceful_shutdown=20, log_config=None, proxy_headers=False)


if __name__ == "__main__":
    main()
