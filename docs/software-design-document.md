# Software Design Document: Product Catalog MCP Server

## Document control

| Field | Value |
|---|---|
| **System** | Product Catalog MCP Server (`mcp-server`) |
| **Software version** | 0.11.1 |
| **MCP specification** | 2026-07-28, dual-era (also serves 2025-11-25 and 2025-06-18 clients) |
| **Document status** | Living document. Update in the same pull request as any change to exposure, tools, data stores, external calls or authentication. |
| **Owner** | See [CODEOWNERS](../.github/CODEOWNERS). Service owner and on-call: to assign ([runbook](runbook.md)). |
| **Last reviewed** | 2026-11-29 |
| **Structure** | Based on IEEE 1016 (Software Design Descriptions), with a threat-modeling section (§9) |
| **Machine-readable model** | [threat-modeling/tm.py](threat-modeling/tm.py) (OWASP pytm). Same IDs (C*, TB*, DF*) as §9. |

### Revision history

| Date | Version | Change |
|---|---|---|
| 2026-11-29 | 1.0 | First version: components, boundaries, data flows, controls, risks |
| 2026-11-29 | 1.1 | Full SDD: requirements, detailed design, interfaces, configuration, error handling, quality attributes, observability, deployment, testing, operations, decisions, roadmap, glossary |
| 2026-11-29 | 1.2 | Phase 4: OAuth 2.1 resource server (ADR 0011), guarded Redis writes (ADR 0012), audit log, CI/CD deploy; threats T18 to T20 |
| 2026-11-29 | 1.3 | Voice follow-ups (ADR 0013), downstream HTTP client and deferred tools (ADR 0014), tool schema snapshot (ADR 0015); component C18, boundary TB9, data flows DF18 to DF20, threats T21 and T22 |

### Contents

1. [Introduction](#1-introduction)
2. [System overview](#2-system-overview)
3. [Requirements and constraints](#3-requirements-and-constraints)
4. [Architecture](#4-architecture)
5. [Detailed design](#5-detailed-design)
6. [Interface design](#6-interface-design)
7. [Data design](#7-data-design)
8. [Configuration](#8-configuration)
9. [Security design and threat model](#9-security-design-and-threat-model)
10. [Error handling](#10-error-handling)
11. [Quality attributes](#11-quality-attributes)
12. [Observability](#12-observability)
13. [Deployment](#13-deployment)
14. [Build, release and supply chain](#14-build-release-and-supply-chain)
15. [Testing and verification](#15-testing-and-verification)
16. [Operations](#16-operations)
17. [Design decisions](#17-design-decisions)
18. [Risks, open issues and roadmap](#18-risks-open-issues-and-roadmap)
19. [Glossary](#19-glossary)

---

## 1. Introduction

### 1.1 Purpose
This document describes the design of the Product Catalog MCP Server in one place, for engineers who build or operate it, for security reviewers, and for threat-modeling tools. Where it summarizes another document, that document is linked and is the source of truth.

### 1.2 Scope
The server exposes product catalog data to AI agents (LLM clients) through the [Model Context Protocol](https://modelcontextprotocol.io) over stateless Streamable HTTP. It also offers a voice-first product finder and, when turned on, tools for inspecting a Redis keyspace while debugging: read-only by default, with guarded single-key writes when authentication is on. As an OAuth 2.1 resource server it can validate access tokens from an external authorization server.

| In scope | Out of scope |
|---|---|
| MCP server process and its code layers | MCP clients (agents, IDEs, Postman) |
| nginx edge proxy | The LLM that drives the client |
| Rate-limit Redis and the optional Redis tools target | The real catalog database (v1 uses an in-memory sample) |
| Observability: metrics, alerts, dashboard, tracing, logs | The platform's log store, secret manager and OTLP collector internals; the OAuth authorization server (IdP) itself |
| Container image, CI pipeline, VM deploy script | Hosting platform choice (still open) |

### 1.3 Audience

| Reader | Sections to read first |
|---|---|
| New engineer | 2, 4, 5, 6, 15 |
| Security reviewer or threat modeler | 2.3, 9, 10, 14, 18 |
| Operator or on-call | 8, 12, 13, 16 |
| Product or tool designer | 3, 6.2, 11 |

### 1.4 References

| Document | Holds |
|---|---|
| [architecture.md](architecture.md) | Layers, request flow, how to extend |
| [tool-catalog.md](tool-catalog.md) | Tool, prompt and resource contracts |
| [threat-model.md](threat-model.md) | Threat register T1 to T20 |
| [data-handling.md](data-handling.md) | Logging, redaction, retention, secrets |
| [runbook.md](runbook.md) | Alerts, procedures, load test and eval results |
| [versioning.md](versioning.md) | Breaking-change rules, release checklist |
| [mcp-server-production-requirements.md](mcp-server-production-requirements.md) | Full production checklist (§ numbers) |
| [mcp-server-roadmap.md](mcp-server-roadmap.md) | Phases 0 to 4 and progress |
| [decisions/](decisions/) | Architecture decision records 0001 to 0012 |
| [threat-modeling/](threat-modeling/README.md) | pytm model and how to use it |
| MCP specification 2026-07-28 | https://modelcontextprotocol.io/specification/2026-07-28 |

### 1.5 Conventions
- **C*n*** = component, **TB*n*** = trust boundary, **DF*n*** = data flow, **T*n*** = threat (threat-model.md), **ADR *nnnn*** = decision record.
- Settings are environment variables; defaults are given in §8.

---

## 2. System overview

### 2.1 Context
AI agents need catalog lookups during a task ("find a wireless mouse under $25"). The server gives them a small set of typed tools (read-only, except guarded Redis writes) with clear descriptions, strict schemas and bounded output, and protects the catalog backend from runaway agents.

```mermaid
flowchart LR
  U[User] --> A[AI agent / MCP client]
  A -- "MCP over HTTP (POST /mcp)" --> S[Product Catalog MCP Server]
  S --> CAT[(Catalog data)]
  S -. opt-in .-> API[Third-party APIs]
  S -. opt-in .-> R[(Developer Redis)]
  S --> OBS[Metrics, logs, traces]
```

### 2.2 Capabilities

| Capability | How | Default |
|---|---|---|
| Search and fetch catalog products | `search_products`, `get_product` | On |
| Voice-first finding | `find_products`: spoken input, `speak` sentence, ≤ 3 items | On (`MCP_VOICE_TOOLS_ENABLED`) |
| Voice follow-ups | Slow searches become background jobs (`job_id` → `get_find_result`, `cancel_find`); answers carry a `result_id` for `describe_match` | On with voice tools; state in `MCP_REDIS_URL` when set |
| Deferred tool calls | Any tool past its deadline (`MCP_TOOL_DEADLINES`) returns a `job_id`; `get_job_result` reads it | On with voice tools; opt-in per tool |
| Third-party APIs | `DownstreamHttpClient`: timeouts, retries, circuit breaker, OAuth client credentials, daily quota; `HttpProductRepository` example | Off (`MCP_CATALOG_API_URL`) |
| Redis debugging | 7 read-only `redis_*` tools, a resource template and a prompt | Off (`MCP_REDIS_TOOLS_ENABLED`) |
| Redis writes | `redis_set`, `redis_hset`, `redis_del`: one key, allow-listed, dry run then signed confirmation | Off (`MCP_REDIS_TOOLS_MODE=readwrite`, needs auth) |
| Authentication | OAuth 2.1 resource server: JWT validation, scopes per request, per-user rate limits, RFC 9728 discovery | Off (`MCP_AUTH_MODE`; staged `off` → `optional` → `required`) |
| Audit | `mcp_server.audit` line per tool call, resource read, prompt get and applied write | On |
| Guided workflows | Prompts `find_product`, `debug_redis_key` | On / with Redis tools |
| Attachable context | Resources `catalog://categories`, `redis://keys/{key}` | On / with Redis tools |
| Abuse and cost protection | Rate limits, loop detection, concurrency cap, cache, daily quota | On (quota off until a paid API) |
| Operations | Health, readiness, Prometheus metrics, OpenTelemetry traces, JSON logs | On (traces when an endpoint is set) |

### 2.3 Security posture at a glance

| Property | Current state | Source |
|---|---|---|
| Exposure | Internal network only (private ingress or VPN). Binds to `127.0.0.1` by default. | [ADR 0001](decisions/0001-exposure-and-auth.md) |
| Authentication | OAuth 2.1 bearer tokens (JWT), validated locally against the issuer's JWKS. **Default `MCP_AUTH_MODE=off`**: until a deployment moves to `optional` or `required`, network reachability is the only access control. | [ADR 0011](decisions/0011-oauth-resource-server.md) |
| Authorization | Scopes per request: `catalog:read`, `redis:read`, `redis:write`. Anonymous callers in `optional` mode keep `MCP_AUTH_ANONYMOUS_SCOPES` (never `redis:write`). | ADR 0011 |
| Write operations | Only the 3 Redis write tools, only with `readwrite` mode + auth on + `redis:write` + key allow-list + signed confirmation. Everything else is read-only. | [ADR 0012](decisions/0012-guarded-redis-writes.md) |
| Accountability | Audit log with token subject, OAuth client ID and client IP | ADR 0011 |
| Session state | None. Stateless; any instance serves any request. | [ADR 0002](decisions/0002-stateless-transport.md) |
| Secrets | Environment variables from a secret manager. Never in code, the image or responses. | [data-handling.md](data-handling.md) |
| Data classification | Catalog: internal, non-sensitive. Redis tools target: **may be sensitive**. | [T13](threat-model.md) |

---

## 3. Requirements and constraints

### 3.1 Functional requirements

| ID | Requirement | Met by |
|---|---|---|
| FR1 | Find products by name, category and stock, paginated | `search_products` |
| FR2 | Return full details for a known SKU | `get_product` |
| FR3 | Understand spoken requests (spoken numbers, price limits, misheard names) and answer in one call with a read-aloud sentence | `find_products`, `voice_search.py` |
| FR4 | Let a developer's model inspect a Redis keyspace read-only, confined to a key prefix | `redis_*` tools, ADR 0007 |
| FR5 | Offer guided prompts and attachable resources | ADR 0008 |
| FR6 | Tell the model what to do next on every error | Error mapping (§10) |
| FR7 | Report version and build | `serverInfo`, `/healthz` |
| FR8 | Authenticate callers with OAuth 2.1 tokens and authorize each request by scope, with a migration path that doesn't break existing clients | ADR 0011 |
| FR9 | Let an authorized user's model change one allow-listed Redis key, only after a preview of the exact change | `redis_set`, `redis_hset`, `redis_del`, ADR 0012 |
| FR10 | Record who read data, ran a tool or changed a key | Audit log |

### 3.2 Non-functional requirements

| ID | Requirement | Target | Status |
|---|---|---|---|
| NFR1 | Throughput | 1,000 req/min expected; tested to 2× peak (~340 req/s) | ✅ 378 req/s on compose stack |
| NFR2 | Latency | p95 < 500 ms overall; per tool: search 300 ms, get 200 ms, find 300 ms | ✅ p95 4 ms in load test |
| NFR3 | Error rate | < 1% under load; alert above 2% of tool calls | ✅ 0% in load test |
| NFR4 | Availability | 2+ stateless instances, rolling deploys, circuit breaker | ✅ design; SLOs over 2 weeks pending |
| NFR5 | Model accuracy | Eval pass rate ≥ 90% | ⏳ first paid run pending |
| NFR6 | Security | Internal-only, token auth with scopes, read-only by default, guarded writes, strict input, redacted logs, audit, pinned supply chain | ✅ built; auth rollout staged (§9) |
| NFR7 | Maintainability | Clean architecture enforced by test; data source swappable | ✅ |
| NFR8 | Compatibility | Tool schemas are a public API (SemVer); dual-era MCP | ✅ contract test |

### 3.3 Constraints
- Python 3.13, official `mcp` SDK `>=2.3,<3`, Uvicorn ([ADR 0003](decisions/0003-stack-and-hosting.md)).
- No write tool without authentication: `readwrite` refuses to start with `MCP_AUTH_MODE=off`.
- Every tool must be read-only or idempotent, because nginx retries POSTs on another replica (`non_idempotent`, ADR 0009).
- No server-to-client requests (stateless JSON), so write confirmation is a two-step tool call, not MCP elicitation.
- Stateless transport: no server-pushed notifications, sampling or elicitation.
- Hosting target not chosen yet; the design must run on Kubernetes, ECS, Cloud Run or a Docker VM.

### 3.4 Assumptions
- Everyone who can reach the server on the network may read catalog data while auth is `off` or `optional`.
- An OAuth 2.1 / OIDC provider (Entra ID, Okta, Auth0, Keycloak, …) issues short-lived JWT access tokens with `aud` set to `MCP_AUTH_RESOURCE_URL`.
- Redis tools are enabled only where everyone on that network may read the target Redis.
- The platform provides TLS at ingress, a secret manager and a log store with 30-day retention.

---

## 4. Architecture

### 4.1 Style
Clean (layered) architecture. Dependencies point inward only; [tests/test_architecture.py](../tests/test_architecture.py) fails the build if a layer imports something it shouldn't ([ADR 0004](decisions/0004-clean-architecture.md)).

```
            ┌───────────────────────────────────────────────┐
            │ bootstrap.py  (composition root: wires layers) │
            └───────────────────────────────────────────────┘
                   │                          │
     ┌─────────────▼─────────────┐  ┌─────────▼──────────────────┐
     │ interface/                │  │ infrastructure/            │
     │  mcp_tools.py             │  │  product_repository.py     │
     │  redis_tools.py           │  │  repository_decorators.py  │
     │  prompts_resources.py     │  │  redis_keyspace.py         │
     │  strict_server.py         │  │  ratelimit.py resilience.py│
     │  http_middleware.py       │  │  observability.py logging  │
     └─────────────┬─────────────┘  └─────────┬──────────────────┘
                   │                          │ implements ports
     ┌─────────────▼──────────────────────────▼──┐
     │ application/  product_service.py           │
     │   keyspace_service.py  voice_search.py     │
     └─────────────┬──────────────────────────────┘
     ┌─────────────▼──────────────────────────────┐
     │ domain/  models.py errors.py ports.py      │
     │          keyspace.py  (standard lib only)  │
     └────────────────────────────────────────────┘
```

### 4.2 Layers

| Layer | Folder | Holds | May import |
|---|---|---|---|
| Domain | `src/mcp_server/domain/` | Entities (`Product`, `Page`, `ProductQuery`, `KeyInfo`, `HashValue`, …), domain errors, ports (`ProductRepository`, `RateLimiter`, `KeyspaceReader`) | Standard library only |
| Application | `src/mcp_server/application/` | Use cases: `ProductService`, `KeyspaceService`, voice search | Domain |
| Infrastructure | `src/mcp_server/infrastructure/` | Repositories and decorators, Redis rate limiter, Redis keyspace reader, resilience, metrics, tracing, logging, request context | Domain, I/O libraries |
| Interface | `src/mcp_server/interface/` | Tool, prompt and resource adapters; `StrictMCPServer`; `GuardMiddleware`; health and metrics routes | Application, domain, observability and limiters, MCP SDK |
| Composition root | `src/mcp_server/bootstrap.py` | Builds and wires objects; `main()` entry point (`mcp-server` script) | Everything |

### 4.3 Runtime view (production-shaped)

```mermaid
flowchart LR
  C1[MCP client] -->|HTTPS| LB[Ingress / TLS]
  LB --> C2[nginx :8080]
  C2 --> C3a[MCP server #1 :8000]
  C2 --> C3b[MCP server #2 :8000]
  C3a & C3b --> C5[(Rate-limit Redis)]
  C3a & C3b -. opt-in .-> C6[(Redis tools target)]
  C7[Prometheus] -->|/metrics| C3a & C3b
  C8[Grafana] --> C7
  C3a & C3b -->|OTLP| C9[Collector]
  C3a & C3b -->|stdout| C10[(Logs)]
```

---

## 5. Detailed design

### 5.1 Request lifecycle

```mermaid
sequenceDiagram
  participant C as Client
  participant N as nginx
  participant G as GuardMiddleware
  participant S as MCP SDK
  participant T as Tool adapter
  participant U as Use case
  participant R as Repository chain
  C->>N: POST /mcp (JSON-RPC)
  N->>G: + X-Forwarded-For, X-Request-Id
  G->>G: request ID, method, protocol header, body cap, token + scope, limits, loop check, concurrency, audit
  G->>S: buffered body
  S->>S: Host/Origin, envelope, Mcp-Method/Name, schema validation
  S->>T: typed arguments
  T->>U: domain query
  U->>R: Caching → Budgeted → Resilient → source
  R-->>U: result or domain error
  U-->>T: result
  T-->>S: capped structuredContent or isError
  S-->>C: JSON-RPC result (+ x-request-id)
```

1. **`GuardMiddleware`** ([http_middleware.py](../src/mcp_server/interface/http_middleware.py)): validates or mints the request ID; strips any client-sent `x-mcp-auth-subject`; serves the protected resource metadata; returns `405` for GET/DELETE; verifies a bearer token if sent (`401 invalid_token`) and switches the rate-limit key to `user:<sub>`; decides the required scope for the method and target (`401`, or `403 insufficient_scope`); writes the audit line; checks the `MCP-Protocol-Version` header against the envelope (`400`); enforces the body cap (`413`); applies global, per-client and per-tool rate limits and loop detection (`429` + `Retry-After`); enforces per-instance concurrency (`503`); opens the server trace span; writes the access log and HTTP metrics. `/healthz`, `/readyz` and `/metrics` skip the limits.
2. **MCP SDK transport**: Host and Origin validation (`403`), `_meta` envelope and `Mcp-Method`/`Mcp-Name` checks, `server/discover`, JSON-RPC parsing, schema validation, `resultType` and cache hints.
3. **`StrictMCPServer`** ([strict_server.py](../src/mcp_server/interface/strict_server.py)): rejects unknown arguments and turns validation failures into clean `isError` messages.
4. **Tool adapter** (`_run_tool` in [mcp_tools.py](../src/mcp_server/interface/mcp_tools.py)): builds the domain query, calls the use case, maps errors, caps output, records metrics, logs and spans.
5. **Use case** (application): business rules.
6. **Repository decorators** (outermost first): `CachingProductRepository` → `BudgetedProductRepository` → `ResilientProductRepository` → `InMemoryProductRepository`. Cache hits never spend quota; retries count as one budgeted call ([ADR 0006](decisions/0006-phase3-scope.md)).

### 5.2 Components by module

| Module | Responsibility | Key details |
|---|---|---|
| `domain/models.py` | Catalog entities and queries | `Product(sku, name, category, price, in_stock)`, `ProductQuery`, `Page` |
| `domain/keyspace.py` | Redis result types | `KeyInfo`, `HashValue`, list and stream results |
| `domain/errors.py` | Domain errors | `ProductNotFound`, `DownstreamUnavailable`, `QuotaExceeded`, `KeyNotFound`, `WrongKeyType`, `KeyOutsidePrefix`, `WriteNotAllowed`, `ConfirmationInvalid`, `VoiceJobNotFound`, `VoiceResultNotFound`, `ChoiceOutOfRange`, `DownstreamRejected`, `DownstreamQuotaExceeded` |
| `domain/ports.py` | Protocols | `ProductRepository`, `RateLimiter`, `KeyspaceReader`, `KeyspaceWriter`, `ShortLivedStore` |
| `domain/auth.py` | Identity | `Principal(subject, scopes, client_id)`, scope constants, `InvalidToken`, `TokenVerifier` port |
| `application/product_service.py` | Search and get rules | Pagination, not-found rules, readiness check |
| `application/voice_search.py` | Voice finding | Spoken numbers to digits, price cues ("under", "up to"), stock cues, stop words, fuzzy match (threshold 0.8), max 3 spoken items, spoken prices |
| `application/background_jobs.py` | Background jobs (ADR 0013) | Run work against a deadline or hand back a `job_id` (96 random bits); status pending/done/failed/cancelled; bound to owner and kind; lease (job timeout + 5 s) turns a lost job into failed; drained on shutdown (`MCP_JOB_DRAIN_S`); at most `MCP_VOICE_MAX_JOBS` per instance; cancel across instances by flag |
| `application/voice_sessions.py` | Voice follow-ups | `find_products` on the job runner; result handles (SKUs only, TTL `MCP_VOICE_RESULT_TTL_S`); `describe_match` reads details fresh |
| `application/keyspace_service.py` | Redis rules | Prefix enforcement, type checks, result caps, decoding, binary detection |
| `application/keyspace_writes.py` | Guarded writes | Prefix + allow-list check; value cap; TTL 1 s to 30 days; no type replacement; dry run returns before/after and an HMAC-SHA256 confirmation over operation, key, arguments, caller and previewed-value fingerprint, valid 300 s; apply only if the value still matches; repeat returns "Already applied." |
| `application/authorization.py` | Policy | Scope per method and target; `off`/`optional`/`required`; anonymous never holds `redis:write` |
| `infrastructure/product_repository.py` | Data source | `InMemoryProductRepository` (sample catalog) |
| `infrastructure/http_downstream.py` | Third-party HTTP (ADR 0014) | `DownstreamHttpClient`: per-call timeout; retries on timeouts, 429, 5xx for idempotent requests; circuit breaker; OAuth2 client-credentials token cached and refreshed early, one retry on 401; optional `DailyQuota`; 404 → `None`, other 4xx → `DownstreamRejected`, 401/403 after refresh → `DownstreamUnavailable`; bodies, tokens, secrets never logged |
| `infrastructure/http_product_repository.py` | HTTP catalog | `ProductRepository` over `GET /products`, `/products/{sku}`, `/health`; ≤ 200 items; bad shapes → `DownstreamUnavailable` |
| `infrastructure/voice_store.py` | Voice state | `RedisShortLivedStore` (`mcp:voice:*`, JSON with TTL, on `MCP_REDIS_URL`) or `InMemoryShortLivedStore` (bounded, single instance) |
| `infrastructure/repository_decorators.py` | Cross-cutting repository behaviour | TTL + LRU cache (30 s, 1,000 entries, caches not-found), daily quota per UTC day, resilience wrapper |
| `infrastructure/resilience.py` | Fault tolerance | Timeout 10 s; 3 attempts, jittered backoff 0.1 s to 1 s; circuit breaker opens after 5 consecutive failures, half-open after 30 s |
| `infrastructure/ratelimit.py` | Rate limiting | Token buckets in Redis (shared) or in process; falls back to per-instance limits if Redis fails |
| `infrastructure/redis_keyspace.py` | Redis tools reader | Read commands (`SCAN`, `TYPE`, `TTL`, `STRLEN`/size, `GET`, `HSCAN`, `LRANGE`, `XRANGE`, `PING`, `INFO`); ≤ 10 scan calls per tool call. Writer (readwrite only): `SET` (with `EX`), `HSET`, `DEL` on one key. A span per call |
| `infrastructure/jwt_verifier.py` | Token validation | PyJWT + JWKS: asymmetric algorithms only (HS* and `none` refused); exact `iss`; `aud` = resource URL (RFC 8707); `exp`, `sub` required; 30 s leeway; keys cached 10 min; unknown `kid` refresh at most once a minute; runs off the event loop; scopes from `scope` or `scp` |
| `infrastructure/observability.py` | Metrics and tracing | Prometheus registry; OpenTelemetry when `OTEL_EXPORTER_OTLP_ENDPOINT` is set |
| `infrastructure/logging_setup.py` | JSON logs | Redaction of sensitive keys, 200-char truncation, request ID on every record |
| `infrastructure/request_context.py` | Correlation | Request ID context variable; accepted IDs match `^[A-Za-z0-9._:-]{8,128}$` |
| `interface/mcp_tools.py` | Catalog and voice tools, health and metrics routes | Pydantic input and output models, output cap, error mapping |
| `interface/job_tools.py` | Deferred tool calls | `DeferredJobs` (per-tool deadlines, decoders), `get_job_result`, `cancel_find`; owner = verified `sub` or shared `anonymous` |
| `interface/redis_tools.py` | Redis tools | Registered only when enabled; write tools only in `readwrite`; caller `sub` read from the internal header; `redis_write` audit line per applied write (no values) |
| `interface/prompts_resources.py` | Prompts and resources | ADR 0008 |
| `interface/strict_server.py` | Strict argument handling | `additionalProperties: false` behaviour |
| `interface/http_middleware.py` | HTTP guard | See §5.1 |
| `bootstrap.py` | Wiring | `build_app()`, server instructions, cache hints (`tools/list` 5 min, `public`), `main()` |

### 5.3 Extension points

| Change | Where |
|---|---|
| Connect a real database or API | New `ProductRepository` in `infrastructure/`; pass it in `bootstrap.build_app` |
| Slow or paid third-party API, or a tool that may be slow | [slow-downstreams.md](slow-downstreams.md): port, adapter on `DownstreamHttpClient`, `DeferredJobs` + `MCP_TOOL_DEADLINES` |
| New business rule | `application/` |
| New tool | Use case + adapter + [tool-catalog.md](tool-catalog.md) row + contract test + eval cases + per-tool limit |
| New prompt or resource | `interface/prompts_resources.py` + tool catalog |
| New domain (e.g. orders) | Entity and port, service, repository, adapter module |

Every one of these also requires updating §6, §9 and [tm.py](threat-modeling/tm.py) if it adds a data store, external call or new kind of data.

---

## 6. Interface design

### 6.1 HTTP endpoints

| Endpoint | Method | Through nginx? | Response | Controls |
|---|---|---|---|---|
| `/mcp` | POST | Yes | JSON-RPC 2.0 result (JSON) | All of §5.1 |
| `/mcp` | GET, DELETE | Yes | `405` | Stateless: no SSE stream, no sessions |
| `/healthz` | GET | Yes | `{"status":"ok","version":"…","build":"…"}` | No limits |
| `/readyz` | GET | Yes | `200 {"status":"ready"}` or `503 {"status":"not ready"}` | Checks the downstream |
| `/metrics` | GET | **No** (`deny all`) | Prometheus text format | Scraped on the private network by the shared Prometheus (ADR 0010) |
| `/.well-known/oauth-protected-resource` (and `…/mcp`) | GET | Yes | RFC 9728 metadata: `resource`, `authorization_servers`, `scopes_supported`; `Cache-Control: public, max-age=3600` | Only when auth is not `off` |

**Request headers:** `Content-Type: application/json`, `Accept: application/json, text/event-stream`, `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` (2026-07-28), optional `Authorization: Bearer <JWT>`, `X-Client-Id`, `X-Request-Id`, `traceparent`. **Response headers:** `x-request-id`; `Retry-After` on `429`; `WWW-Authenticate: Bearer resource_metadata="…"` on `401` (plus `error="invalid_token"`) and `403` (`error="insufficient_scope", scope="…"`).

**Scopes needed** ([authorization.py](../src/mcp_server/application/authorization.py)):

| Request | Scope |
|---|---|
| `tools/call` catalog and voice tools; `resources/read` `catalog://`; `prompts/get` `find_product` | `catalog:read` |
| `tools/call` `redis_*` read tools; `resources/read` `redis://`; `prompts/get` `debug_redis_key` | `redis:read` |
| `tools/call` `redis_set`, `redis_hset`, `redis_del` | `redis:write` |
| `tools/list`, `server/discover`, other listing | none (valid identity in `required` mode) |

### 6.2 MCP tools
Read tools: annotations `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`. `cancel_find`: `readOnlyHint=false`, `destructiveHint=false` (changes only the caller's own job). Write tools: `readOnlyHint=false`, `destructiveHint=true`, `idempotentHint=true`, `openWorldHint=false`. All tools: typed `outputSchema` with `structuredContent`; output capped at 20,000 characters; > 10 identical calls per client per minute rejected as a loop.

| Tool | Inputs | Output | Per-client limit | Latency budget |
|---|---|---|---|---|
| `search_products` | `query` (1–100), `category` (enum, opt.), `in_stock_only` (bool), `page` (1–1000), `page_size` (1–50) | `items[]`, `page`, `total`, `has_more`, `truncated`, `note` | 60/min | p95 < 300 ms |
| `get_product` | `sku` (`SKU-\d{4}`) | `sku`, `name`, `category`, `price`, `in_stock` | 120/min | p95 < 200 ms |
| `find_products` | `utterance` (1–300), `max_price` (> 0, opt.), `in_stock_only` (opt.), `category` (opt.) | `speak`, `items[]` (≤ 3: `sku`, `name`, `price`, `price_spoken`, `in_stock`), `more_available`, `understood`, `needs_clarification`, `options[]`, `timed_out`, `job_id`, `result_id` | 60/min | p95 < 300 ms; deadline `MCP_VOICE_DEADLINE_S` (1.5 s) |
| `get_find_result` | `job_id` (`job_` + 16) | Same as `find_products` | 120/min | p95 < 100 ms |
| `describe_match` | `result_id` (`res_` + 16), `choice` (1–3) | `speak`, `item` | 60/min | p95 < 200 ms |
| `get_job_result` | `job_id` | `status`, `tool`, `message`, `result` | 120/min | p95 < 100 ms |
| `cancel_find` | `job_id` | `cancelled`, `speak` | 30/min | p95 < 100 ms |
| `redis_info` | none | `mode`, `key_prefix`, `max_results`, `connected`, `server_version`, `tools` | shared limit | live |
| `redis_scan_keys` | `pattern` (opt.), `cursor` (≥ 0) | `keys`, `next_cursor`, `truncated` | shared limit | live |
| `redis_key_info` | `key` | `type`, `ttl_s`, `size` | shared limit | live |
| `redis_get` | `key` | `value`, `binary`, `truncated`, `length`, `ttl_s` | shared limit | live |
| `redis_hgetall` | `key` | `fields`, `total_fields`, `truncated` | shared limit | live |
| `redis_lrange` | `key`, `start` (≥ 0), `count` (1–1000) | `items`, `start`, `length`, `truncated` | shared limit | live |
| `redis_xrange` | `key`, `start`, `end`, `count` (1–1000) | `entries`, `length`, `next_start` | shared limit | live |
| `redis_set` ✎ | `key`, `value`, `ttl_s` (1–2592000, opt.), `confirmation` (opt.) | `applied`, `before`, `after`, `confirmation`, `expires_in_s`, `note` | 20/min | live |
| `redis_hset` ✎ | `key`, `field`, `value`, `confirmation` (opt.) | same as `redis_set` | 20/min | live |
| `redis_del` ✎ | `key`, `confirmation` (opt.) | same as `redis_set` | 10/min | live |

✎ **Write flow** ([ADR 0012](decisions/0012-guarded-redis-writes.md)): call 1 without `confirmation` is a dry run that writes nothing and returns the current value, the new value and a confirmation; the model shows the preview to the user. Call 2 with the same arguments and the confirmation applies it, if the caller, change and current value still match and the confirmation is under 5 minutes old. Otherwise the model must preview again. Repeating an applied call returns `applied: true, note: "Already applied."`.

Every client also shares the 100/min per-client and 1,500/min global limits.

### 6.3 Prompts and resources

| Name | Kind | Registered | Purpose |
|---|---|---|---|
| `catalog://categories` | Resource (JSON) | Always | Valid category values |
| `find_product(need)` | Prompt | Always | Search → choose → get flow; forbids inventing products |
| `redis://keys/{key}` | Resource template | With Redis tools | Key type, TTL, size and bounded value; same prefix and caps |
| `debug_redis_key(key, symptom?)` | Prompt | With Redis tools | Guided read-only debugging; treat values as data |

Prompts and resources pass the HTTP guard but not per-tool limits or loop detection.

### 6.4 MCP protocol conformance
Dual-era ([ADR 0005](decisions/0005-mcp-2026-07-28.md)): a request with the `_meta` envelope is handled as 2026-07-28, one without as legacy. `server/discover` implemented; `ping` returns `-32601`; no `Mcp-Session-Id`; `listChanged: false`; `tools/list` cache hint 5 min `public`. Not used: subscriptions, MRTR, sampling, roots, logging, HTTP+SSE. Each rule has a test in `tests/test_interface.py`.

### 6.5 Compatibility
Tool names, input schemas and output shapes are a public API ([versioning.md](versioning.md)). Removing or renaming anything, or tightening a limit, is a major version. Deprecated items keep working for one minor release or 30 days, whichever is longer. `test_tools_list_contract` fails on accidental change.

---

## 7. Data design

### 7.1 Data entities

| Entity | Fields | Store | Lifetime |
|---|---|---|---|
| Product | `sku` (`SKU-dddd`), `name`, `category` (enum), `price`, `in_stock` | C4 (in-memory sample) or C18 via `HttpProductRepository` | Static sample, or as the API serves it |
| Cached result | Query key → result or not-found | In-process LRU, per instance | 30 s, max 1,000 entries |
| Rate-limit bucket | Limiter + client key (+ tool) → tokens | C5 Redis, or in process | Rolling minute |
| Loop fingerprint | Client + tool + argument hash → count | Per instance | Rolling minute |
| Quota counter | Calls today | In process | Resets 00:00 UTC |
| Voice job | `job_id` → owner, kind (tool), status, value (the tool's result) | C5 Redis (`mcp:voice:job:*`) or in process | `MCP_VOICE_RESULT_TTL_S` (300 s) |
| Result handle | `result_id` → owner, up to 3 SKUs | C5 Redis (`mcp:voice:result:*`) or in process | `MCP_VOICE_RESULT_TTL_S` (300 s) |
| Downstream access token | OAuth token for a third-party API | In process, per client | Until 60 s before `expires_in` |
| Redis tools data | Whatever the developer's Redis holds | C6 (not owned by this system) | Not stored by the server; changed only by applied writes |
| Principal | Token `sub`, scopes, OAuth client ID | Per request, in memory | Request |
| JWKS signing keys | Issuer public keys | In process | 10 min cache |
| Write confirmation | HMAC token (operation, key, arguments, caller, value fingerprint, expiry) | Held by the client; nothing stored server-side | 5 min |
| Audit record | Request ID, subject or `anonymous`, client ID, client key, method, target, status; `redis_write`: subject, tool, key, operation | `mcp_server.audit` logger → access-controlled store | Proposed 1 year |
| Log record | Time, request ID, client, method, path, status, latency, tool, outcome, redacted args | C10 | 30 days |
| Metric series | See §12.1 | Prometheus | 13 months |
| Trace span | Tool, request ID, latency, downstream call | C9 | 7 days |

### 7.2 Data classification and handling

| Data | Classification | Logged? | Returned to clients? |
|---|---|---|---|
| Catalog data | Internal | Outcome only | Yes |
| Tool arguments | Internal | Yes, **redacted** and truncated | Echoed in `understood` (voice) |
| Redis values | **May be sensitive** | **No** | Yes (capped) |
| Client IP and `X-Client-Id` | Internal (personal data in some jurisdictions) | Yes, access log | No |
| Token subject (`sub`) and OAuth client ID | Personal data when it identifies a person | Yes, audit log | No |
| Access tokens | **Secret** | **Never** (header redacted) | Never echoed |
| Redis write values | **May be sensitive** | **No** (key and operation only) | In the dry-run preview (≤ 500 chars) |
| Voice job and result data (parsed search words, SKUs, spoken answer) | Internal | No | Only to the owning caller |
| Secrets (Redis URLs with passwords, `MCP_REDIS_TOOLS_CONFIRM_SECRET`, `MCP_CATALOG_API_CLIENT_SECRET`, downstream access tokens, API keys) | **Secret** | No | Never |

**Redaction** ([logging_setup.py](../src/mcp_server/infrastructure/logging_setup.py)): keys `password`, `token`, `secret`, `api_key`, `authorization`, `email`, `phone` become `[REDACTED]`; strings over 200 characters are truncated; tool results are never logged. New fields that may hold personal data must be added to `REDACT_KEYS` in the same change.

**Retention** (to confirm with the platform team): logs 30 days, metrics 13 months, traces 7 days, audit log 1 year (proposed, separate store with access control).

---

## 8. Configuration
All settings are environment variables, read in [config.py](../src/mcp_server/config.py). Template: [.env.example](../.env.example). Invalid values stop the server at startup.

| Group | Variable | Default | Notes |
|---|---|---|---|
| Version | `MCP_SERVICE_VERSION` | from `pyproject.toml` | Must be semver |
| | `MCP_BUILD_ID` | empty | Git SHA or image digest |
| Network | `MCP_HOST` | `127.0.0.1` | `0.0.0.0` only in a private network |
| | `MCP_PORT` | `8000` | |
| | `MCP_ALLOWED_HOSTS` | `localhost:*,127.0.0.1:*` | DNS-rebinding protection |
| | `MCP_ALLOWED_ORIGINS` | `http://localhost,http://127.0.0.1` | Per environment |
| | `MCP_TRUSTED_PROXIES` | empty | IPs whose `X-Forwarded-For` is trusted |
| Limits | `MCP_MAX_BODY_BYTES` | `1048576` | |
| | `MCP_GLOBAL_RATE_PER_MIN` | `1500` | |
| | `MCP_CLIENT_RATE_PER_MIN` | `100` | |
| | `MCP_TOOL_RATE_LIMITS` | `search_products=60,get_product=120,find_products=60,get_find_result=120,get_job_result=120,cancel_find=30,describe_match=60,redis_set=20,redis_hset=20,redis_del=10` | Per client |
| | `MCP_LOOP_MAX_REPEATS_PER_MIN` | `10` | 0 disables |
| | `MCP_MAX_CONCURRENCY` | `64` | Per instance |
| | `MCP_MAX_OUTPUT_CHARS` | `20000` | |
| | `MCP_DOWNSTREAM_TIMEOUT_S` | `10` | |
| | `MCP_DOWNSTREAM_DAILY_QUOTA` | `0` (off) | Set before connecting a paid API |
| Cache | `MCP_CACHE_TTL_S` | `30` | 0 disables |
| | `MCP_CACHE_MAX_ENTRIES` | `1000` | |
| Shared state | `MCP_REDIS_URL` | empty | Required with 2+ instances |
| Voice | `MCP_VOICE_TOOLS_ENABLED` | `true` | |
| | `MCP_VOICE_DEADLINE_S` | `1.5` | Then "still looking" + `job_id` |
| | `MCP_VOICE_RESULT_TTL_S` | `300` | Jobs and result handles |
| | `MCP_VOICE_JOB_TIMEOUT_S` | `30` | Longest background search |
| | `MCP_VOICE_MAX_JOBS` | `100` | Per instance |
| | `MCP_JOB_DRAIN_S` | `15` | Shutdown drain for background jobs; < 20 |
| Deferred tools | `MCP_TOOL_DEADLINES` | empty | `tool=seconds,…`; > 0 |
| Catalog API | `MCP_CATALOG_API_URL` | empty (sample data) | https unless localhost |
| | `MCP_CATALOG_API_TOKEN_URL`, `_CLIENT_ID`, `_CLIENT_SECRET` | empty | All three or none; secret is **secret** |
| Redis tools | `MCP_REDIS_TOOLS_ENABLED` | `false` | Read [T13](threat-model.md) first |
| | `MCP_REDIS_TOOLS_URL` | `redis://localhost:6379/0` | `redis://` or `rediss://`; must differ from `MCP_REDIS_URL` |
| | `MCP_REDIS_TOOLS_MODE` | `readonly` | `readwrite` needs `MCP_AUTH_MODE` `optional` or `required` |
| | `MCP_REDIS_TOOLS_KEY_PREFIX` | empty | No glob characters |
| | `MCP_REDIS_TOOLS_MAX_RESULTS` | `100` | ≥ 1 |
| | `MCP_REDIS_TOOLS_WRITE_PATTERNS` | empty | readwrite: **required** glob allow-list, each under the prefix |
| | `MCP_REDIS_TOOLS_MAX_WRITE_BYTES` | `65536` | 1 to 1,048,576 |
| | `MCP_REDIS_TOOLS_CONFIRM_SECRET` | empty | readwrite: **required**, ≥ 32 random chars, same on every instance; **secret** |
| Authentication | `MCP_AUTH_MODE` | `off` | `off` / `optional` / `required` |
| | `MCP_AUTH_ISSUER` | empty | Exact `iss`; https; required unless `off` |
| | `MCP_AUTH_JWKS_URL` | empty | https; required unless `off` |
| | `MCP_AUTH_RESOURCE_URL` | empty | This server's URL as clients call it; must equal token `aud`; required unless `off` |
| | `MCP_AUTH_ALGORITHMS` | `RS256,ES256` | Asymmetric only |
| | `MCP_AUTH_ANONYMOUS_SCOPES` | `catalog:read,redis:read` | `optional` mode only; `redis:write` always removed |
| Observability | `MCP_LOG_LEVEL` | `INFO` | |
| | `OTEL_EXPORTER_OTLP_ENDPOINT` | empty | Tracing off when empty |
| | `OTEL_SERVICE_NAME` | `mcp-server` | |
| Evals only | `ANTHROPIC_API_KEY` | empty | Not used by the server |

**Startup validation:** semver version; Redis tools URL scheme, mode, prefix and max results; the Redis tools target must not be the rate-limit store (host, port and database compared, credentials ignored); auth mode valid, with issuer, JWKS and resource URLs set and https; readwrite needs auth on, write patterns under the prefix and a confirmation secret of ≥ 32 bytes; voice durations and tool deadlines > 0; catalog API URLs https (unless localhost) with all or none of the OAuth settings.

---

## 9. Security design and threat model
This section is the input for threat modeling. [tm.py](threat-modeling/tm.py) encodes §9.1 to §9.3 with the same IDs.

### 9.1 Components

| ID | Component | Type | Runs as / where | Notes |
|---|---|---|---|---|
| C1 | MCP client (agent, IDE, Postman) | External entity | Internal network | Untrusted; may be driven by a prompt-injected LLM; sends a bearer token when auth is on |
| C2 | nginx edge | Process | Container, port 8080 (VM: fixed IP 172.28.0.10) | Sets `X-Forwarded-For`, passes or mints `X-Request-Id`, 1 MB cap, denies `/metrics`, re-resolves replicas every 10 s |
| C3 | MCP server (×N) | Process | Container, UID 10001, read-only root FS, port 8000 | Python 3.13, MCP SDK, Uvicorn; stateless; OAuth resource server (validates, never issues tokens) |
| C4 | Catalog repository | Data store | In process (sample), or C18 over HTTP | Read-only; cache, budget and resilience decorators (or `DownstreamHttpClient`) |
| C5 | Rate-limit and voice-state Redis | Data store | Redis 7, no persistence | Rate-limit counters and voice jobs/results (`mcp:voice:*`, TTL 5 min); never reachable by tools |
| C6 | Redis tools target | Data store | Developer or team Redis | **Opt-in**; read-only by default; guarded single-key writes in `readwrite`; prefix-scoped; capped |
| C7 | Prometheus | Process | Container, `127.0.0.1:9090` | Scrapes each replica directly; loads alert rules |
| C8 | Grafana | Process | Shared stack (ADR 0010), `127.0.0.1:3000` | Login required; anonymous access and sign-up off |
| C9 | OTLP collector | External entity | Platform | When `OTEL_EXPORTER_OTLP_ENDPOINT` is set |
| C10 | Log sink | Data store | Platform (stdout; VM: json-file 20 MB × 5) | Redacted JSON; 30 days |
| C11 | Secret manager | External entity | Platform | Injects environment variables |
| C12 | GitHub Actions CI | Process | GitHub runner | Lint, tests, lock check, `pip-audit`, image build, smoke test |
| C13 | PyPI, Docker Hub, GHCR | External entity | Internet | Hash- and digest-pinned inputs; GHCR holds deploy images |
| C14 | LLM provider (evals only) | External entity | Anthropic API | `evals/run_evals.py` only; never at runtime |
| C15 | OAuth authorization server (IdP) | External entity | Entra ID, Okta, Auth0, Keycloak, … | Issues tokens to C1; publishes JWKS fetched by C3 |
| C16 | Audit log store | Data store | Platform, access-controlled | `mcp_server.audit` records; proposed 1-year retention |
| C17 | Docker VM | Process (host) | Private network | Runs C2, C3, C5; deployed over SSH by C12 (`deploy.yml`) |
| C18 | Third-party API (opt-in) | External entity | Internet or partner network | E.g. a catalog API (`MCP_CATALOG_API_URL`); called only through `DownstreamHttpClient` over https |

### 9.2 Trust boundaries

| ID | Boundary | Between | What crosses it |
|---|---|---|---|
| TB1 | Internal network edge | C1 ↔ C2 | Every MCP request; bearer token when auth is on (otherwise none) |
| TB2 | Container network | C2 ↔ C3, C3 ↔ C5, C7 → C3, C8 → C7 | Proxied requests, counters, scrapes |
| TB3 | Developer data | C3 ↔ C6 | Possibly sensitive Redis data |
| TB4 | Platform services | C3 → C9, C10; C11 → C3 | Traces, logs, secrets |
| TB5 | Supply chain | C13 → C12 → image → host | Dependencies, base image, Actions, deploy image |
| TB6 | Model context | Tool results → C1's LLM | Data a model may treat as instructions; write previews the model asks the user to approve |
| TB7 | Identity provider | C1 ↔ C15, C3 → C15 | Token issuance (client side), JWKS keys (server side) |
| TB8 | Deployment | C12 → C17 | SSH (pinned host key), image pull token, deploy files |
| TB9 | Third-party APIs | C3 → C18 | Queries, catalog data, OAuth client credentials |

### 9.3 Data flows

| ID | From → To | Protocol | Data | Classification | Boundary |
|---|---|---|---|---|---|
| DF1 | C1 → C2 | HTTPS POST `/mcp`, TLS at ingress | Calls, arguments, headers | Internal | TB1 |
| DF2 | C2 → C1 | HTTPS (JSON) | Results, errors, 4xx/5xx | Internal (Redis: sensitive) | TB1, TB6 |
| DF3 | C2 → C3 | HTTP/1.1 keepalive | DF1 + `X-Forwarded-For` | Internal | TB2 |
| DF4 | C3 → C4 | In process | Queries and results | Internal | none |
| DF5 | C3 ↔ C5 | Redis | Counters | Internal | TB2 |
| DF6 | C3 ↔ C6 | Redis (`redis://`/`rediss://`) | Read commands and values; in `readwrite`, `SET`/`HSET`/`DEL` on one allow-listed key | **Sensitive** | TB3 |
| DF7 | C7 → C3 | HTTP `/metrics` | Metrics | Internal | TB2 |
| DF8 | C3 → C9 | OTLP/HTTP | Spans, no argument values | Internal | TB4 |
| DF9 | C3 → C10 | stdout | Redacted logs | Internal | TB4 |
| DF10 | C11 → C3 | Environment | Redis URLs, quotas, endpoints | **Secret** | TB4 |
| DF11 | C13 → C12 | HTTPS | Pinned packages and base image | Public | TB5 |
| DF12 | C8 → C7 | HTTP | PromQL | Internal | TB2 |
| DF13 | C1 ↔ C15 | HTTPS (OAuth 2.1) | Authorization flow, access token | **Secret** (token) | TB7 |
| DF14 | C3 → C15 | HTTPS | JWKS fetch (public keys) | Public | TB7 |
| DF15 | C3 → C16 | Log pipeline | Audit records (subject, client, target, status; no values or tokens) | Personal data | TB4 |
| DF16 | C12 → C17 | SSH | Deploy files, image tag, short-lived GHCR pull token | **Secret** (token) | TB8 |
| DF17 | C2 → C1 | HTTPS | `401`/`403` with `WWW-Authenticate`; protected resource metadata | Public | TB1 |
| DF18 | C3 ↔ C5 | Redis | Voice jobs and result handles (owner, SKUs, parsed words, spoken answer) | Internal | TB2 |
| DF19 | C3 → C18 | HTTPS | Downstream queries and responses | Internal | TB9 |
| DF20 | C3 → C18 | HTTPS (OAuth 2.0 client credentials) | Client secret, access token | **Secret** | TB9 |

```mermaid
flowchart LR
  subgraph TB1["Internal network (TB1)"]
    C1[MCP client / agent]
  end
  subgraph TB2["Container network (TB2)"]
    C2[nginx edge]
    C3[MCP server ×N]
    C4[(Catalog repo)]
    C5[(Rate-limit Redis)]
    C7[Prometheus]
    C8[Grafana]
  end
  subgraph TB3["Developer data (TB3)"]
    C6[(Redis tools target<br/>opt-in)]
  end
  subgraph TB4["Platform (TB4)"]
    C9[OTLP collector]
    C10[(Log sink)]
    C11[Secret manager]
  end
  subgraph TB7["Identity provider (TB7)"]
    C15[OAuth authorization server]
  end
  subgraph TB9["Third-party APIs (TB9)"]
    C18[Third-party API<br/>opt-in]
  end
  subgraph TB5["Supply chain (TB5)"]
    C13[PyPI / registries]
    C12[GitHub Actions]
  end
  C1 -- DF1 --> C2
  C2 -- DF2 --> C1
  C2 -- DF3 --> C3
  C3 -- DF4 --> C4
  C3 <-- DF5 --> C5
  C3 <-- DF6 read / guarded write --> C6
  C7 -- DF7 --> C3
  C8 -- DF12 --> C7
  C3 -- DF8 --> C9
  C3 -- DF9 --> C10
  C11 -- DF10 --> C3
  C13 -- DF11 --> C12
  C1 <-- DF13 token --> C15
  C3 -- DF14 JWKS --> C15
  C3 -- DF15 audit --> C10
  C3 <-- DF18 voice state --> C5
  C3 -- DF19 / DF20 --> C18
```

### 9.4 Assets

| Asset | Where | Confidentiality | Integrity | Availability |
|---|---|---|---|---|
| Catalog data | C4 | Low | Medium | Medium |
| Redis tools target data | C6 | **High** | **High** (writable in `readwrite`) | Low |
| Access tokens and JWKS trust | C1, C15, C3 | **High** | **High** (forged keys = any identity) | Medium (JWKS outage = no new keys) |
| Confirmation secret | Env (DF10) | **High** | **High** (lets a caller skip the preview) | Low |
| Audit log | C16 | Medium (personal data) | **High** (evidence) | Medium |
| Rate-limit counters | C5 | Low | Medium | Medium (falls back to local) |
| Voice jobs and results | C5 | Medium (another caller's searches) | Medium | Low (expire in minutes) |
| Downstream credentials and quota | Env, C3 | **High** | Medium | Medium (quota drained = outage) |
| Credentials and API keys | DF10, CI secrets | **High** | High | Medium |
| Logs and traces | C9, C10 | Medium | Medium | Low |
| Image and lock files | GHCR, repo | Low | **High** | Medium |
| Availability and downstream budget | C3 | n/a | n/a | High |

### 9.5 STRIDE summary

| STRIDE | Main exposure | Controls | Threats |
|---|---|---|---|
| Spoofing | Anonymous access while auth is `off`/`optional`; forged or stolen tokens; spoofed `X-Client-Id`, `X-Forwarded-For` or internal subject header | JWT validation (JWKS, asymmetric, `iss`, `aud`, `exp`); per-user limits; staged auth; trusted proxies only; guard strips `x-mcp-auth-subject`; jobs bound to `sub` | T1, T8, T18, T19, T21 |
| Tampering | Model-driven Redis writes; unencrypted internal traffic; supply chain | Write scope, allow-list, one key, dry run + HMAC confirmation bound to the previewed value, no type replacement; `rediss://`; hashes, digests, SHA-pinned Actions | T10, T16, T20 |
| Repudiation | Anonymous callers | Audit log with `sub` and client ID; `redis_write` audit per applied write; request IDs end to end | T12, T19 |
| Information disclosure | Redis data; errors; logs; DNS rebinding | Opt-in, prefix, caps; generic errors; redaction; Host/Origin checks; downstream bodies and secrets never logged | T2, T6, T7, T13, T17, T21, T22 |
| Denial of service | Floods, agent loops, big payloads, cost | Token buckets, loop detection, body cap, concurrency, quota, cache, circuit breaker; job cap per instance; per-downstream quota | T3, T4, T9, T11, T22 |
| Elevation of privilege | Prompt injection leading to writes; scope escalation | `redis:write` never anonymous; confirmation proves preview; structured output; prompts say "treat values as data" | T5, T14, T15, T20 |

### 9.6 Security controls

| Area | Control | Where |
|---|---|---|
| Network | Internal-only ingress; default bind `127.0.0.1`; `/metrics` denied at edge; observability bound to loopback | ADR 0001, `deploy/` |
| DNS rebinding | Host and Origin validation | SDK, `MCP_ALLOWED_HOSTS`, `MCP_ALLOWED_ORIGINS` |
| Client identity | `X-Forwarded-For` only from `MCP_TRUSTED_PROXIES` (VM: exact nginx IP) | `http_middleware.py`, `docker-compose.vm.yml` |
| Abuse and cost | Token buckets, loop detection, concurrency cap, daily quota, cache | middleware, `ratelimit.py`, decorators |
| Input | Strict schemas, unknown arguments rejected, patterns and ranges, body cap | `strict_server.py`, `mcp_tools.py` |
| Output | 20,000-char cap, pagination, structured data, Redis element cut at 1,000 chars | `mcp_tools.py`, `keyspace_service.py` |
| Authentication | OAuth 2.1 resource server; JWT validation; RFC 9728 discovery; staged `MCP_AUTH_MODE` | `jwt_verifier.py`, `http_middleware.py`, ADR 0011 |
| Authorization | Scope per request, checked in the guard before the SDK; anonymous scopes limited | `authorization.py` |
| Audit | `mcp_server.audit` per data access and per applied write | `http_middleware.py`, `redis_tools.py` |
| Redis tools | Opt-in; prefix without globs, re-filtered; `SCAN` not `KEYS`; isolated from rate-limit store; writes only per ADR 0012 (auth, scope, allow-list, cap, dry run, HMAC confirmation, idempotent repeat, 20/10 per min) | `config.py`, `keyspace_writes.py`, ADR 0007, ADR 0012 |
| Errors | Generic messages; stack traces only in logs | `mcp_tools.py` |
| Logging | Redaction, truncation, no results, validated request IDs | `logging_setup.py`, `request_context.py` |
| Resilience | Timeout, retries, circuit breaker | `resilience.py` |
| Downstream APIs | One client for every HTTP API: https, timeouts, retries (idempotent only), circuit breaker, OAuth client credentials, daily quota, mapped errors | `http_downstream.py`, ADR 0014 |
| Voice state | Owner-bound jobs and handles, 96-bit ids, strict id patterns, 5 min TTL, job cap | `background_jobs.py`, `voice_sessions.py`, ADR 0013 |
| Container | Non-root, read-only root FS, tmpfs `/tmp`, healthcheck, restart policy | `Dockerfile`, compose files |
| Supply chain | See §14 | `.github/`, lock files |

### 9.7 Threat register
Authoritative list: [threat-model.md](threat-model.md).

| # | Threat | Status |
|---|---|---|
| T1 | Anyone on the network calls any tool | Controlled (internal; auth available, staged) |
| T2 | DNS rebinding | ✅ |
| T3 | Floods and runaway agents | ✅ shared limits |
| T4 | Oversized or malformed payloads | ✅ |
| T5 | Prompt injection via returned data | Partial |
| T6 | Internals leaked in errors | ✅ |
| T7 | Sensitive data in logs | ✅ |
| T8 | Client-ID spoofing | ✅ Fixed by auth; residual while anonymous allowed |
| T9 | Downstream cost abuse | ✅ control ready |
| T10 | Compromised dependency or build input | ✅ (residual: malicious accepted update) |
| T11 | Agent loop | ✅ |
| T12 | Log or header injection via request ID | ✅ |
| T13 | Redis tools expose a developer Redis | Accepted while internal; set anonymous scopes to `catalog:read` to close |
| T14 | Prompt injection via Redis values | Partial |
| T15 | Voice tool free text | ✅ controls |
| T16 | Unencrypted internal traffic | Accepted while internal |
| T17 | Grafana without login | Mitigated: login required, admin password from `.env` |
| T18 | Forged, stolen or replayed tokens | ✅ controls; residual: stolen token valid until `exp` |
| T19 | Anonymous access lingering after auth ships | Open until mode is `required` |
| T20 | Model overwrites or deletes data | ✅ controls; residual: clients that auto-approve tools |
| T21 | Another caller reads or cancels a voice job or result | ✅ controls (0.9.0); residual: anonymous callers share one owner |
| T22 | Third-party secret leaks or paid quota drained | ✅ controls (0.10.0); residual: quota counted per replica |

---

## 10. Error handling

| Raised in | Error | Client sees |
|---|---|---|
| Application | `ProductNotFound` | `isError: true`, "…Use search_products to find valid SKUs." |
| Infrastructure | `DownstreamUnavailable` (timeout, connection, circuit open) | `isError: true`, "…temporarily unavailable. Retry in a few seconds." (voice: spoken wording) |
| Application | `QuotaExceeded` | `isError: true`, "Daily catalog capacity has been reached…" |
| Application | `KeyNotFound`, `WrongKeyType`, `KeyOutsidePrefix` | `isError: true`, naming the right tool or prefix |
| Application (writes) | `WriteNotAllowed` (outside allow-list, too large) | `isError: true`, listing the writable patterns |
| Application (writes) | `ConfirmationInvalid` (missing, expired, other change or caller, value moved) | `isError: true`, "preview again" |
| Middleware | Missing token in `required` mode, or anonymous caller needs more scope | HTTP `401` + `WWW-Authenticate` |
| Middleware | Invalid, expired, wrong-audience or wrong-issuer token | HTTP `401` `invalid_token` (reason, never the token) |
| Middleware | Token lacks scope | HTTP `403` `insufficient_scope`, `scope="…"` |
| SDK / `StrictMCPServer` | Invalid or unknown arguments | `isError: true`, "Invalid arguments for <tool>: <field>: <rule>…" |
| Anywhere | Unexpected exception | `isError: true`, "Internal error…" (details only in logs) |
| Middleware | Rate limit / loop | HTTP `429` + `Retry-After` |
| Middleware | Overload | HTTP `503` |
| Middleware | Body too large | HTTP `413` |
| Middleware | Protocol header mismatch | HTTP `400` / `-32020` |
| SDK | Bad Host or Origin | HTTP `403` |
| Middleware | GET or DELETE | HTTP `405` |

Tool-call outcomes logged and counted: `ok`, `tool_error`, `unavailable`, `cancelled`, `error`.

---

## 11. Quality attributes

| Attribute | Design choice | Evidence |
|---|---|---|
| Performance | In-process cache, stateless JSON responses, keepalive at nginx | Load test: 378 req/s, p95 4 ms, p99 34 ms |
| Scalability | Stateless instances; limits shared through Redis | 2-instance load split 11,346 / 11,395 |
| Availability | 2+ replicas; zero-downtime rolling deploy; 20 s drain on SIGTERM; Redis outage falls back to local limits | `deploy/vm/deploy.sh`, runbook |
| Resilience | Timeout, retries, circuit breaker; `/readyz` reports downstream health | `resilience.py`, tests |
| Security | §9 | Threat register, abuse tests |
| Maintainability | Clean architecture, ports, enforced imports | `test_architecture.py` |
| Usability for models | Descriptions say when to use each tool; actionable errors; voice output | Eval suites |
| Freshness | Data may be up to 30 s stale (cache); Redis reads are live | ADR 0006 |

---

## 12. Observability

### 12.1 Metrics (`/metrics`)

| Metric | Meaning |
|---|---|
| `mcp_http_requests_total`, `mcp_http_request_seconds` | HTTP traffic and latency |
| `mcp_tool_calls_total{tool,outcome}`, `mcp_tool_call_seconds` | Tool calls and latency |
| `mcp_rate_limited_total{limiter}` | `429` rejections by limiter |
| `mcp_overloaded_total`, `mcp_in_flight_requests` | Concurrency |
| `mcp_agent_loops_detected_total` | Loop rejections |
| `mcp_cache_events_total{result}` | Cache hits and misses |
| `mcp_downstream_circuit_open` | Circuit state (1 = open) |
| `mcp_downstream_quota_used`, `_limit`, `_rejected_total` | Daily quota |
| `mcp_voice_outcomes_total{outcome}` | `find_products`: answered, clarified, no_match, timed_out, pending |
| `mcp_background_jobs_total{tool,outcome}` | Deferred calls: in_time, deferred, overloaded |
| `mcp_downstream_http_total{downstream,outcome}`, `mcp_downstream_http_seconds` | Third-party calls: ok, rejected, unavailable, quota_exceeded; latency with retries |

Client IPs are deliberately not metric labels (unbounded cardinality); per-client traffic comes from access logs.

### 12.2 Alerts ([prometheus-alerts.yml](../deploy/observability/prometheus-alerts.yml))

| Alert | Condition | Severity |
|---|---|---|
| `MCPHighErrorRate` | > 2% of tool calls `error`/`unavailable` for 5 min | page |
| `MCPLatencyOverSLO` | p95 > 500 ms for 10 min | ticket |
| `MCPRateLimitSpike` | > 100 rejections/min for 5 min | ticket |
| `MCPOverloaded` | Any concurrency rejections for 5 min | ticket |
| `MCPCircuitOpen` | Circuit open 2 min | page |
| `MCPInstanceDown` | Scrape target down 2 min | page |
| `MCPAgentLoopDetected` | > 5 loops in 10 min | ticket |
| `MCPDownstreamQuotaNearlyUsed` | > 80% of quota | ticket |
| `MCPDownstreamQuotaExhausted` | Quota rejections | page |

### 12.3 Dashboard
Grafana "MCP server: traffic" ([mcp-traffic.json](../deploy/observability/grafana/dashboards/mcp-traffic.json)): requests/min, 5xx, rejections, per-tool calls, outcomes, p95 and error ratio, limiter breakdown, loops, in-flight per instance, cache hit ratio, quota and circuit.

### 12.4 Tracing and logs
- One server span per request, continuing the caller's `traceparent`; tool and downstream spans (`downstream.search`, `downstream.redis.get`, …) as children; `mcp.request_id` on spans.
- One JSON log line per request and per tool call, with the same `request_id` (also logged by nginx as `rid=`).

---

## 13. Deployment

### 13.1 Environments

| Environment | How | Notes |
|---|---|---|
| Local | `.venv/bin/mcp-server` on `127.0.0.1:8000` | VS Code launch configs in `.vscode/launch.json` |
| Production-shaped | `docker compose -f deploy/docker-compose.yml up --build` | nginx :8080 → 2 replicas → Redis; Prometheus and Grafana: shared stack in `deploy/observability/` (ADR 0010) |
| Docker VM | `deploy/vm/deploy.sh <image-tag>` with [docker-compose.vm.yml](../deploy/vm/docker-compose.vm.yml) | Image from GHCR; fixed subnet `172.28.0.0/24`; nginx at `172.28.0.10` (the only trusted proxy); `restart: unless-stopped`; log rotation 20 MB × 5 |
| Managed platform | Kubernetes, ECS or Cloud Run (to decide) | Uses `/healthz` and `/readyz`; LB timeout > 45 s |

### 13.2 Container
Base `python:3.13-slim` pinned by digest; dependencies installed with `--require-hashes`; runs as UID 10001; read-only root FS with tmpfs `/tmp`; `HEALTHCHECK` on `/healthz` every 30 s; port 8000; `MCP_BUILD_ID` build argument.

### 13.3 Rolling deploy (VM, [ADR 0009](decisions/0009-docker-vm-rolling-deploy.md))
1. Pull `MCP_IMAGE_REPO:<tag>` (default 2 replicas). Monitoring is the separate shared stack (ADR 0010).
2. Start new replicas beside the old ones; wait up to 90 s for healthy.
3. If any new replica fails, remove the new ones and keep the old (automatic rollback).
4. Wait 12 s for nginx to re-resolve DNS, disconnect the old replicas from the network and reload nginx, then stop them with a 25 s grace period (20 s drain).
5. Rollback later = run again with the previous tag.

### 13.4 Production checklist
`MCP_HOST=0.0.0.0`, `MCP_ALLOWED_HOSTS`, `MCP_ALLOWED_ORIGINS`, `MCP_TRUSTED_PROXIES`, `MCP_REDIS_URL` (2+ instances), `MCP_BUILD_ID`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `MCP_DOWNSTREAM_DAILY_QUOTA` before any paid API. Before exposure widens beyond the private network: WAF or gateway, only `POST /mcp` from outside, re-review §9 ([runbook](runbook.md#if-exposure-widens-waf-or-gateway)).

---

## 14. Build, release and supply chain

| Step | Detail |
|---|---|
| Dependencies | Runtime: `mcp[cli]>=2.3,<3`, `uvicorn`, `redis`, `prometheus-client`, `opentelemetry-sdk`, OTLP HTTP exporter. Dev: `anthropic`, `ruff`, `pytest`, `fakeredis[lua]`, `locust` |
| Lock files | `requirements.lock.txt`, `requirements-dev.lock.txt`, exact versions with hashes, generated in the base image |
| CI `test` job | Hashed install → lock freshness check → `ruff check .` → `pytest -q` → `pip-audit` |
| CI `image` job | `docker build` → run container → `/healthz` and `/readyz` smoke test → on green `main`, publish `ghcr.io/<owner>/mcp-server:<short-sha>` and `:main` |
| CD `Deploy` workflow | After CI on `main` (or manual with any tag): `production` environment (add required reviewers to gate), SSH with pinned host key, ships `deploy/` files, short-lived job token for the GHCR pull then logout, runs `deploy.sh <tag>`; skipped until VM secrets exist; one deploy at a time |
| Pinning | Actions by commit SHA; base image by digest |
| Updates | Dependabot PRs (pip, Actions, Docker); read changelogs before merging |
| Repository | CODEOWNERS; branch protection on `main` requiring `CI / test` and `CI / image`; secret scanning; private vulnerability reporting ([SECURITY.md](../SECURITY.md)) |
| Versioning | SemVer from `pyproject.toml`; [CHANGELOG.md](../CHANGELOG.md); release checklist in [versioning.md](versioning.md) |

---

## 15. Testing and verification

| Suite | Covers |
|---|---|
| `test_architecture.py` | Layer import rules |
| `test_interface.py` | Tool contract (`tools/list` names and annotations), MCP 2026-07-28 conformance, guard behaviour, errors |
| `test_tool_schema_snapshot.py` | Full `tools/list` schemas pinned in `tests/snapshots/` (ADR 0015): breaking changes fail with versioning guidance; description changes warn to rerun paid evals |
| `test_application.py` | Use-case rules |
| `test_infrastructure.py` | Repositories, resilience, rate limiter |
| `test_phase3.py` | Cache, quota, per-tool limits, loop detection, request IDs |
| `test_redis_tools.py`, `test_redis_tools_config.py` | Redis tools, prefix escape, caps, config validation, store isolation |
| `test_auth.py` | Token validation (signature, algorithms, issuer, audience, expiry, `kid` refresh), modes, scopes, 401/403 challenges, metadata, per-user limits, audit, subject-header stripping |
| `test_redis_writes.py` | Allow-list, caps, dry run, confirmation binding and expiry, lost-update check, idempotent repeat, audit |
| `test_voice_search.py` | Spoken numbers, price and stock cues, fuzzy matching, clarification, voice deadline |
| `test_voice_sessions.py`, `test_job_tools.py` | Background jobs, owner binding, cancel, expiry, Redis store across instances, result handles, deferred tools, `get_job_result` |
| `test_http_downstream.py` | Retries, 404/4xx mapping, breaker, transport errors, non-idempotent POST, OAuth refresh on 401, quota, HTTP catalog, settings validation |
| `test_tracing.py` | Span parenting and attributes |
| `test_evals_dataset.py` | Eval cases valid against live schemas |
| Model evals | `evals/cases.jsonl` (27) and `evals/redis_cases.jsonl` (9) and `evals/redis_write_cases.jsonl` (7); deterministic grader; 90% threshold; paid, run per release |
| Load test | `loadtest/locustfile.py`; target 2× peak; p95 < 500 ms, errors < 1% |

---

## 16. Operations
See [runbook.md](runbook.md) for each alert's steps. Summary:

| Procedure | Action |
|---|---|
| Health | `/healthz` (up), `/readyz` (can serve) |
| Find a request | `x-request-id` → nginx `rid=` and app `request_id` |
| Block a client | Deny rule at LB or WAF (no app blocklist) |
| Scale out | Add instances; Redis required with 2+ |
| Roll back | Redeploy previous tag (safe within a minor version) |
| Restart | Rolling; 20 s drain |
| Redis outage | Automatic per-instance limits; warning logged |
| Update dependencies | Regenerate lock files in the base image (runbook command) |

---

## 17. Design decisions

| ADR | Decision | Status |
|---|---|---|
| [0001](decisions/0001-exposure-and-auth.md) | Internal-only exposure, no auth at launch, read-only until Phase 4 | Accepted; auth part amended by 0011 |
| [0002](decisions/0002-stateless-transport.md) | Stateless Streamable HTTP with JSON responses | Accepted |
| [0003](decisions/0003-stack-and-hosting.md) | Python MCP SDK 2.x, containerized; hosting open | Accepted (hosting open) |
| [0004](decisions/0004-clean-architecture.md) | Clean layered architecture | Accepted |
| [0005](decisions/0005-mcp-2026-07-28.md) | MCP 2026-07-28, dual-era | Accepted |
| [0006](decisions/0006-phase3-scope.md) | Phase 3: cache, abuse controls, evals | Accepted |
| [0007](decisions/0007-redis-tools.md) | Redis tools: typed, read-only, isolated, opt-in | Accepted |
| [0008](decisions/0008-prompts-and-resources.md) | Prompts and resources | Accepted |
| [0009](decisions/0009-docker-vm-rolling-deploy.md) | Rolling deploy on a single Docker VM | Accepted |
| [0010](decisions/0010-shared-observability-stack.md) | One shared observability stack for all MCP servers | Accepted |
| [0011](decisions/0011-oauth-resource-server.md) | OAuth 2.1 resource server, scopes per request, staged migration; amends 0001 | Accepted |
| [0012](decisions/0012-guarded-redis-writes.md) | Guarded Redis writes: two-step confirmation, allow-list, auth required | Accepted |
| [0013](decisions/0013-voice-short-lived-state.md) | Short-lived voice state: background searches and result handles; amends 0002 | Accepted |
| [0014](decisions/0014-downstream-http-and-deferred-tools.md) | One HTTP client for every downstream; deferred tool calls | Accepted |
| [0015](decisions/0015-tool-schema-snapshot.md) | Gate the tool surface with a schema snapshot | Accepted |

---

## 18. Risks, open issues and roadmap

### 18.1 Accepted risks
- **Auth off by default (T1, T13, T19).** Built, but each deployment must move `off` → `optional` → `required`; until then anyone on the network can call the tools.
- **Stolen tokens (T18).** Valid until `exp`; keep token lifetimes short at the IdP.
- **Auto-approved writes (T20).** The confirmation proves a preview, not human approval; keep `MCP_REDIS_TOOLS_WRITE_PATTERNS` narrow and `redis:write` rare.
- **Deletes can't be undone (T20).** `redis_del` previews type (and value for strings) only.
- **Redis tools expose a developer Redis (T13).** Enable only where everyone on the network may read it.
- **Prompt injection (T5, T14, T15).** Reduced, not eliminated; writes are gated by scope, allow-list and preview.
- **Unencrypted internal traffic (T16).** Use `rediss://` for sensitive targets.
- **Shared Grafana admin account (T17).** Login is required; add per-person accounts or SSO before wider use.
- **Stale data up to 30 s** from the cache.
- **Anonymous voice jobs share one owner (T21).** Only the 96-bit id protects them until `MCP_AUTH_MODE=required`.
- **Background jobs run in-process (ADR 0014).** A restart or redeploy stops running jobs: they get `MCP_JOB_DRAIN_S` to finish, then read as failed ("try again"), and the lease covers crashes; a cancel on another replica only discards the result. Move to a queue and workers if jobs must survive restarts ([slow-downstreams.md](slow-downstreams.md#is-it-scalable)).
- **Without `MCP_REDIS_URL`, voice follow-ups are single-instance.** A follow-up on another replica gets "not found".

### 18.2 Open issues

| Issue | Owner |
|---|---|
| Managed hosting target (VM deploy works today) | Phase 0 |
| Choose the IdP; register the app and scopes; move to `optional` | Phase 4 rollout |
| Reach `required` mode (no anonymous callers for 2 weeks) | Phase 4 exit |
| Route `mcp_server.audit` to an access-controlled store; confirm 1-year retention | Before `optional` |
| MCP elicitation for write confirmation when the transport allows it | Later |
| Traffic shape: is 1,000/min average or peak? | Phase 0 |
| Named service owner and on-call | Before production |
| 2 weeks of production SLOs | Phase 2 exit |
| First paid eval runs (catalog and Redis) | Phase 3 |
| Quota counter is per instance (catalog `MCP_DOWNSTREAM_DAILY_QUOTA` and `DownstreamHttpClient` quotas, T22); move to a Redis counter if a paid API bills across instances | When a paid API connects |

### 18.3 Roadmap ([mcp-server-roadmap.md](mcp-server-roadmap.md))

| Phase | Theme | Status |
|---|---|---|
| 0 | Decide | Mostly done (hosting, traffic shape open) |
| 1 | Minimal safe server | Done (0.1.0) |
| 2 | Production launch | In progress |
| 3 | Quality and scale | Mostly done (evals pending) |
| 4 | Trust: OAuth 2.1, per-user limits, audit, guarded Redis writes | Built (ADR 0011, 0012); rollout `off` → `optional` → `required` pending |

Any new write tool must be idempotent (nginx POST retries), go through ADR 0012's safeguards, and update §2.3, §9, threat-model.md and tm.py in the same change.

---

## 19. Glossary

| Term | Meaning |
|---|---|
| MCP | Model Context Protocol: a standard for giving AI models tools, prompts and resources |
| Tool / prompt / resource | MCP primitives triggered by the model / the user / the client |
| Dual-era | Serving both 2026-07-28 and 2025-x MCP clients |
| `_meta` envelope | Per-request protocol version and capabilities in MCP 2026-07-28 |
| Agent loop | An agent repeating the same tool call with the same arguments |
| Token bucket | Rate-limit algorithm allowing bursts up to a refill rate |
| Circuit breaker | Stops calling a failing downstream for a while, then tries one call |
| Port / adapter | Interface in the domain / its implementation in an outer layer |
| STRIDE | Spoofing, Tampering, Repudiation, Information disclosure, Denial of service, Elevation of privilege |
| pytm | OWASP Python framework for threat models as code |
| SLO | Service-level objective |
| OAuth 2.1 resource server | A service that accepts access tokens from an authorization server it trusts, without issuing them |
| JWKS | JSON Web Key Set: the issuer's published public signing keys |
| `sub` / `aud` / `iss` | Token subject (caller), audience (intended server), issuer |
| Scope | Permission carried in a token (`catalog:read`, `redis:read`, `redis:write`) |
| RFC 9728 / RFC 8707 | Protected resource metadata / resource indicators (audience binding) |
| Dry run / confirmation | First write call previews; second applies with the signed token from the first |
