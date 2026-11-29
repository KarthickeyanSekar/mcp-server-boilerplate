"""Composition root: the only module that knows every layer and wires them together."""

from __future__ import annotations

import contextlib
import logging

from mcp.server.caching import CACHEABLE_METHODS, CacheHint
from mcp.server.transport_security import TransportSecuritySettings

from . import __version__
from .application.authorization import AuthorizationPolicy
from .application.background_jobs import BackgroundJobs
from .application.keyspace_service import KeyspaceService
from .application.keyspace_writes import KeyspaceWriteService
from .application.product_service import ProductService
from .application.voice_search import VoiceSearchService
from .application.voice_sessions import VoiceSessionService
from .config import Settings
from .domain.auth import ALL_SCOPES
from .domain.ports import ProductRepository
from .infrastructure.http_downstream import ClientCredentials, DownstreamHttpClient
from .infrastructure.http_product_repository import HttpProductRepository
from .infrastructure.jwt_verifier import JwksTokenVerifier
from .infrastructure.logging_setup import configure as configure_logging
from .infrastructure.observability import setup_tracing
from .infrastructure.product_repository import (
    CATEGORIES,
    InMemoryProductRepository,
    ResilientProductRepository,
)
from .infrastructure.redis_keyspace import RedisKeyspaceReader, RedisKeyspaceWriter
from .infrastructure.repository_decorators import (
    BudgetedProductRepository,
    CachingProductRepository,
    DailyQuota,
    TTLCache,
)
from .infrastructure.voice_store import InMemoryShortLivedStore, RedisShortLivedStore
from .interface.http_middleware import GuardMiddleware
from .interface.job_tools import DeferredJobs, register_job_tools
from .interface.mcp_tools import register_ops_routes, register_tools, run_tool
from .interface.prompts_resources import register_catalog_extras, register_redis_extras
from .interface.redis_tools import REDIS_TOOLS, REDIS_WRITE_TOOLS, register_redis_tools, register_redis_write_tools
from .interface.strict_server import StrictMCPServer

VERSION = __version__
log = logging.getLogger("mcp_server.bootstrap")

# MCP 2026-07-28: list/discover results carry ttlMs + cacheScope. The tool list is static
# and identical for every caller (no auth), so clients may cache it and share it.
CACHE_HINTS = {method: CacheHint(ttl_ms=5 * 60 * 1000, scope="public") for method in CACHEABLE_METHODS}


def _catalog_client(settings: Settings) -> DownstreamHttpClient:
    creds = None
    if settings.catalog_api_token_url:
        creds = ClientCredentials(settings.catalog_api_token_url, settings.catalog_api_client_id,
                                  settings.catalog_api_client_secret)
    return DownstreamHttpClient(settings.catalog_api_url, name="catalog-api", timeout_s=settings.downstream_timeout_s,
                                credentials=creds)


def _drain_jobs_on_shutdown(app, jobs: BackgroundJobs, drain_s: float) -> None:
    """Rolling deploys stop replicas with SIGTERM (deploy/vm/deploy.sh). Uvicorn drains HTTP requests, not
    background jobs, so finish or fail those too; otherwise callers poll a dead job until its TTL."""
    inner = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(a):
        async with inner(a) as state:
            try:
                yield state
            finally:
                failed = await jobs.drain(drain_s)
                if failed:
                    log.warning("background jobs stopped at shutdown", extra={"failed": failed})

    app.router.lifespan_context = lifespan


def build_app(settings: Settings | None = None, repository: ProductRepository | None = None, limiters=None,
              keyspace_reader=None, token_verifier=None, keyspace_writer=None, voice_store=None):
    settings = settings or Settings()
    if repository is None and settings.catalog_api_url:
        # DownstreamHttpClient already brings timeout, retries and a circuit breaker (decision 0014).
        repo: ProductRepository = HttpProductRepository(_catalog_client(settings))
    else:
        repo = ResilientProductRepository(repository or InMemoryProductRepository(), settings.downstream_timeout_s)
    if settings.downstream_daily_quota > 0:
        repo = BudgetedProductRepository(repo, DailyQuota(settings.downstream_daily_quota))
    if settings.cache_ttl_s > 0:
        repo = CachingProductRepository(repo, TTLCache(settings.cache_ttl_s, settings.cache_max_entries))
    service = ProductService(repo)

    mcp = StrictMCPServer(
        name="product-catalog",
        version=settings.service_version,
        instructions="Read-only product catalog. Use search_products to find items, get_product for one SKU. "
                     "In voice conversations use find_products and read its `speak` field aloud; follow up "
                     "with get_find_result (job_id) or describe_match (result_id).",
        log_level=settings.log_level,  # type: ignore[arg-type]
        cache_hints=CACHE_HINTS,
        # Stateless, static tool list: no subscriptions/listen stream, so listChanged is false.
        subscriptions=False,
    )
    voice = None
    jobs = None
    if settings.voice_tools_enabled:
        # Shared Redis when configured, so a job started on one replica can be checked on another.
        store = voice_store or (RedisShortLivedStore.from_url(settings.redis_url) if settings.redis_url
                                else InMemoryShortLivedStore())
        jobs = BackgroundJobs(store, deadline_s=settings.voice_deadline_s, ttl_s=settings.voice_result_ttl_s,
                              max_jobs=settings.voice_max_jobs, job_timeout_s=settings.voice_job_timeout_s)
    if settings.voice_tools_enabled:
        voice = VoiceSessionService(VoiceSearchService(repo), repo, jobs, job_timeout_s=settings.voice_job_timeout_s,
                                    deadline_s=settings.tool_deadlines.get("find_products"))
    deferred = DeferredJobs(jobs, settings.tool_deadlines) if jobs is not None else None
    register_tools(mcp, service, CATEGORIES, settings.max_output_chars, voice, deferred)
    if deferred is not None:
        register_job_tools(mcp, deferred, run_tool)
    register_catalog_extras(mcp, CATEGORIES)
    rt = settings.redis_tools
    if rt.enabled:
        reader = keyspace_reader or RedisKeyspaceReader.from_url(rt.url, settings.downstream_timeout_s)
        tools = REDIS_TOOLS + (REDIS_WRITE_TOOLS if not rt.read_only else [])
        keyspace = KeyspaceService(reader, mode=rt.mode, key_prefix=rt.key_prefix, max_results=rt.max_results,
                                   max_value_chars=settings.max_output_chars, tools=tools)
        register_redis_tools(mcp, keyspace)
        register_redis_extras(mcp, keyspace)
        if not rt.read_only:
            writer = keyspace_writer or RedisKeyspaceWriter(reader.client)
            register_redis_write_tools(mcp, KeyspaceWriteService(
                reader, writer, key_prefix=rt.key_prefix, allowed_patterns=rt.write_patterns,
                max_value_bytes=rt.max_write_bytes, secret=rt.confirm_secret.encode()))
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
    if jobs is not None:
        _drain_jobs_on_shutdown(app, jobs, settings.job_drain_s)
    auth = settings.auth
    write_tools = frozenset(REDIS_WRITE_TOOLS) if rt.enabled and not rt.read_only else frozenset()
    policy = AuthorizationPolicy(auth.mode, frozenset(auth.anonymous_scopes), write_tools)
    verifier, metadata = None, None
    if auth.enabled:
        verifier = token_verifier or JwksTokenVerifier(auth.issuer, auth.resource_url, auth.jwks_url, auth.algorithms)
        metadata = {  # RFC 9728
            "resource": auth.resource_url,
            "authorization_servers": [auth.issuer],
            "scopes_supported": [s for s in ALL_SCOPES if rt.enabled or not s.startswith("redis")],
            "bearer_methods_supported": ["header"],
            "resource_name": "product-catalog MCP server",
        }
    return GuardMiddleware(app, settings, limiters, verifier=verifier, policy=policy, resource_metadata=metadata)


def main() -> None:
    import uvicorn

    settings = Settings()
    configure_logging(settings.log_level)
    setup_tracing(settings.service_version)
    uvicorn.run(build_app(settings), host=settings.host, port=settings.port,
                timeout_graceful_shutdown=20, log_config=None, proxy_headers=False)


if __name__ == "__main__":
    main()
