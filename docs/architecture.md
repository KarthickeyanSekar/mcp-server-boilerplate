# Architecture

The server follows a **clean (layered) architecture**. Dependencies point inward only: outer layers know about inner layers, never the reverse. `tests/test_architecture.py` enforces this on every test run.

```
            ┌───────────────────────────────────────────────┐
            │ bootstrap.py  (composition root: wires layers) │
            └───────────────────────────────────────────────┘
                   │                          │
     ┌─────────────▼─────────────┐  ┌─────────▼──────────────────┐
     │ interface/                │  │ infrastructure/            │
     │  mcp_tools.py             │  │  product_repository.py     │
     │  redis_tools.py           │  │  redis_keyspace.py (Redis) │
     │  prompts_resources.py     │  │  ratelimit.py  (Redis)     │
     │  strict_server.py         │  │  resilience.py observ.py   │
     │  http_middleware.py       │  │                            │
     └─────────────┬─────────────┘  └─────────┬──────────────────┘
                   │                          │ implements ports
     ┌─────────────▼──────────────────────────▼──┐
     │ application/  product_service.py           │
     │               keyspace_service.py (use cases)│
     └─────────────┬──────────────────────────────┘
     ┌─────────────▼──────────────────────────────┐
     │ domain/  models.py errors.py ports.py      │
     │          keyspace.py                       │
     │ pure Python, no framework imports          │
     └────────────────────────────────────────────┘
```

## Layers

| Layer | Folder | Holds | May import |
|---|---|---|---|
| **Domain** | `src/mcp_server/domain/` | Entities (`Product`, `Page`; keyspace results such as `KeyInfo`, `HashValue`), domain errors, ports (`ProductRepository`, `RateLimiter`, `KeyspaceReader` protocols) | Standard library only |
| **Application** | `src/mcp_server/application/` | Use cases: `ProductService` (pagination, not-found rules) and `KeyspaceService` (key prefix, type checks, result caps, decoding) | Domain |
| **Infrastructure** | `src/mcp_server/infrastructure/` | Port implementations: repositories, Redis rate limiter, retries and circuit breaker, metrics, tracing, logging | Domain, third-party I/O libraries |
| **Interface** | `src/mcp_server/interface/` | MCP tool schemas and descriptions (catalog and Redis), prompts and resources, `StrictMCPServer` (unknown arguments rejected, clean validation errors), error mapping, output caps, health and metrics routes, HTTP guard middleware | Application, domain, infrastructure (observability and limiters only), MCP SDK |
| **Composition root** | `src/mcp_server/bootstrap.py` | Builds concrete objects and wires them; `main()` entry point | Everything |

## Request flow

1. **`GuardMiddleware`** (interface): request ID (reused from the caller or minted), `405` for GET/DELETE, per-tool limits and agent-loop detection, protocol header vs. envelope check (MCP 2026-07-28), request ID, body-size check, global and per-client rate limits, per-instance concurrency limit, access log and HTTP metrics
2. **MCP SDK transport**: Host and Origin validation, `_meta` envelope and `Mcp-Method`/`Mcp-Name` checks, `server/discover`, JSON-RPC parsing, schema validation of tool arguments, `resultType` and cache hints on results
3. **Tool adapter** (`mcp_tools.py`): builds a domain query, calls the use case, maps domain errors to `ToolError`, caps output, records tool metrics, logs and trace spans
4. **`ProductService`** (application): business rules
5. **Repository decorators** (infrastructure), outermost first:
   - `CachingProductRepository`: TTL + LRU cache of read results
   - `BudgetedProductRepository`: daily downstream call cap (when `MCP_DOWNSTREAM_DAILY_QUOTA` > 0), raises `QuotaExceeded`
   - `ResilientProductRepository`: timeout, retries with jitter, circuit breaker; turns failures into `DownstreamUnavailable`
6. **Repository implementation**: the actual data source (`InMemoryProductRepository` for now)

### Redis tools (opt-in)
When `MCP_REDIS_TOOLS_ENABLED=true`, `bootstrap.build_app` builds `RedisKeyspaceReader` (infrastructure, read commands only, a trace span per call) → `KeyspaceService` (application: prefix and type rules, caps) → `redis_tools.py` and the Redis prompt and resource (interface). Redis connection or timeout errors become `DownstreamUnavailable`. There's no result cache, so reads are live. See [decision 0007](decisions/0007-redis-tools.md).

### Tracing
`GuardMiddleware` opens a server span per request, continuing the caller's `traceparent`. Its context is written into the request headers, so tool spans (in SDK tasks) become children. Downstream calls get their own spans (`downstream.search`, `downstream.redis.get`, …).

## Error mapping

| Raised in | Error | Becomes |
|---|---|---|
| Application | `ProductNotFound` | `isError: true`, "…Use search_products to find valid SKUs." |
| Infrastructure | `DownstreamUnavailable` (timeout, connection error, circuit open) | `isError: true`, "…temporarily unavailable. Retry in a few seconds." |
| Anywhere | Unexpected exception | `isError: true`, "Internal error…" (details only in server logs) |
| Application (budget) | `QuotaExceeded` | `isError: true`, "Daily catalog capacity has been reached…" |
| Application (keyspace) | `KeyNotFound`, `WrongKeyType`, `KeyOutsidePrefix` | `isError: true`, naming the tool or prefix to use |
| SDK validation | Unknown or invalid arguments | `isError: true`, "Invalid arguments for <tool>: <field>: <rule>…" (`StrictMCPServer`) |
| Middleware | Rate limit (global, client, tool, loop) / overload / oversized body | HTTP `429` / `503` / `413` |

## How to extend

| Change | Where |
|---|---|
| Connect a real database or API | New class in `infrastructure/` implementing `ProductRepository`; pass it in `bootstrap.build_app`. For HTTP APIs build on `DownstreamHttpClient` (see `HttpProductRepository`, or set `MCP_CATALOG_API_URL`) |
| Connect a slow or paid third-party API, or make any tool tolerate latency | Follow [slow-downstreams.md](slow-downstreams.md): port, adapter on `DownstreamHttpClient`, `DeferredJobs` + `MCP_TOOL_DEADLINES` |
| New business rule | `application/` |
| New tool | Use case in `application/`, adapter in `interface/mcp_tools.py`, row in [tool-catalog.md](tool-catalog.md), update contract test |
| New prompt or resource | `interface/prompts_resources.py`; record it in [tool-catalog.md](tool-catalog.md) |
| New domain (e.g. orders) | New entity and port in `domain/`, new service, new repository, new tool adapter module |

## Request correlation
`infrastructure/request_context.py` holds the request ID in a context variable. The middleware sets it and also writes it into the request headers, because the MCP SDK runs tool handlers in its own tasks, where the context variable isn't inherited. Tools read it back from `Context.headers`. A log record factory stamps it on every log line; trace spans get `mcp.request_id`.

See [decision 0004](decisions/0004-clean-architecture.md) for why this structure was chosen.
