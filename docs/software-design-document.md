# Software Design Document: Product Catalog MCP Server

## Document control

| Field | Value |
|---|---|
| **System** | Product Catalog MCP Server (`mcp-server`) |
| **Software version** | 0.6.0 (unreleased changes: voice tool, traffic dashboard, VM rolling deploy) |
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
The server exposes product catalog data to AI agents (LLM clients) through the [Model Context Protocol](https://modelcontextprotocol.io) over stateless Streamable HTTP. It also offers a voice-first product finder and, when turned on, read-only tools for inspecting a Redis keyspace while debugging.

| In scope | Out of scope |
|---|---|
| MCP server process and its code layers | MCP clients (agents, IDEs, Postman) |
| nginx edge proxy | The LLM that drives the client |
| Rate-limit Redis and the optional Redis tools target | The real catalog database (v1 uses an in-memory sample) |
| Observability: metrics, alerts, dashboard, tracing, logs | The platform's log store, secret manager and OTLP collector internals |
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
| [threat-model.md](threat-model.md) | Threat register T1 to T17 |
| [data-handling.md](data-handling.md) | Logging, redaction, retention, secrets |
| [runbook.md](runbook.md) | Alerts, procedures, load test and eval results |
| [versioning.md](versioning.md) | Breaking-change rules, release checklist |
| [mcp-server-production-requirements.md](mcp-server-production-requirements.md) | Full production checklist (§ numbers) |
| [mcp-server-roadmap.md](mcp-server-roadmap.md) | Phases 0 to 4 and progress |
| [decisions/](decisions/) | Architecture decision records 0001 to 0008 |
| [threat-modeling/](threat-modeling/README.md) | pytm model and how to use it |
| MCP specification 2026-07-28 | https://modelcontextprotocol.io/specification/2026-07-28 |

### 1.5 Conventions
- **C*n*** = component, **TB*n*** = trust boundary, **DF*n*** = data flow, **T*n*** = threat (threat-model.md), **ADR *nnnn*** = decision record.
- Settings are environment variables; defaults are given in §8.

---

## 2. System overview

### 2.1 Context
AI agents need catalog lookups during a task ("find a wireless mouse under $25"). The server gives them a small set of typed, read-only tools with clear descriptions, strict schemas and bounded output, and protects the catalog backend from runaway agents.

```mermaid
flowchart LR
  U[User] --> A[AI agent / MCP client]
  A -- "MCP over HTTP (POST /mcp)" --> S[Product Catalog MCP Server]
  S --> CAT[(Catalog data)]
  S -. opt-in .-> R[(Developer Redis)]
  S --> OBS[Metrics, logs, traces]
```

### 2.2 Capabilities

| Capability | How | Default |
|---|---|---|
| Search and fetch catalog products | `search_products`, `get_product` | On |
| Voice-first finding | `find_products`: spoken input, `speak` sentence, ≤ 3 items | On (`MCP_VOICE_TOOLS_ENABLED`) |
| Redis debugging | 7 read-only `redis_*` tools, a resource template and a prompt | Off (`MCP_REDIS_TOOLS_ENABLED`) |
| Guided workflows | Prompts `find_product`, `debug_redis_key` | On / with Redis tools |
| Attachable context | Resources `catalog://categories`, `redis://keys/{key}` | On / with Redis tools |
| Abuse and cost protection | Rate limits, loop detection, concurrency cap, cache, daily quota | On (quota off until a paid API) |
| Operations | Health, readiness, Prometheus metrics, OpenTelemetry traces, JSON logs | On (traces when an endpoint is set) |

### 2.3 Security posture at a glance

| Property | Current state | Source |
|---|---|---|
| Exposure | Internal network only (private ingress or VPN). Binds to `127.0.0.1` by default. | [ADR 0001](decisions/0001-exposure-and-auth.md) |
| Authentication | **None** until Phase 4. Network reachability is the only access control. | ADR 0001 |
| Authorization | None. Every caller can call every registered tool. | ADR 0001 |
| Write operations | **None.** All tools are read-only. Redis `readwrite` mode is refused at startup. | [config.py](../src/mcp_server/config.py) |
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

### 3.2 Non-functional requirements

| ID | Requirement | Target | Status |
|---|---|---|---|
| NFR1 | Throughput | 1,000 req/min expected; tested to 2× peak (~340 req/s) | ✅ 378 req/s on compose stack |
| NFR2 | Latency | p95 < 500 ms overall; per tool: search 300 ms, get 200 ms, find 300 ms | ✅ p95 4 ms in load test |
| NFR3 | Error rate | < 1% under load; alert above 2% of tool calls | ✅ 0% in load test |
| NFR4 | Availability | 2+ stateless instances, rolling deploys, circuit breaker | ✅ design; SLOs over 2 weeks pending |
| NFR5 | Model accuracy | Eval pass rate ≥ 90% | ⏳ first paid run pending |
| NFR6 | Security | Internal-only, read-only, strict input, redacted logs, pinned supply chain | ✅ (§9) |
| NFR7 | Maintainability | Clean architecture enforced by test; data source swappable | ✅ |
| NFR8 | Compatibility | Tool schemas are a public API (SemVer); dual-era MCP | ✅ contract test |

### 3.3 Constraints
- Python 3.13, official `mcp` SDK `>=2.3,<3`, Uvicorn ([ADR 0003](decisions/0003-stack-and-hosting.md)).
- No write tools and no Redis `readwrite` mode before authentication (Phase 4).
- Stateless transport: no server-pushed notifications, sampling or elicitation.
- Hosting target not chosen yet; the design must run on Kubernetes, ECS, Cloud Run or a Docker VM.

### 3.4 Assumptions
- Everyone who can reach the server on the network may read catalog data.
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
  G->>G: request ID, method, protocol header, body cap, limits, loop check, concurrency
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

1. **`GuardMiddleware`** ([http_middleware.py](../src/mcp_server/interface/http_middleware.py)): validates or mints the request ID; returns `405` for GET/DELETE; checks the `MCP-Protocol-Version` header against the envelope (`400`); enforces the body cap (`413`); applies global, per-client and per-tool rate limits and loop detection (`429` + `Retry-After`); enforces per-instance concurrency (`503`); opens the server trace span; writes the access log and HTTP metrics. `/healthz`, `/readyz` and `/metrics` skip the limits.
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
| `domain/errors.py` | Domain errors | `ProductNotFound`, `DownstreamUnavailable`, `QuotaExceeded`, `KeyNotFound`, `WrongKeyType`, `KeyOutsidePrefix` |
| `domain/ports.py` | Protocols | `ProductRepository`, `RateLimiter`, `KeyspaceReader` |
| `application/product_service.py` | Search and get rules | Pagination, not-found rules, readiness check |
| `application/voice_search.py` | Voice finding | Spoken numbers to digits, price cues ("under", "up to"), stock cues, stop words, fuzzy match (threshold 0.8), max 3 spoken items, spoken prices |
| `application/keyspace_service.py` | Redis rules | Prefix enforcement, type checks, result caps, decoding, binary detection |
| `infrastructure/product_repository.py` | Data source | `InMemoryProductRepository` (sample catalog) |
| `infrastructure/repository_decorators.py` | Cross-cutting repository behaviour | TTL + LRU cache (30 s, 1,000 entries, caches not-found), daily quota per UTC day, resilience wrapper |
| `infrastructure/resilience.py` | Fault tolerance | Timeout 10 s; 3 attempts, jittered backoff 0.1 s to 1 s; circuit breaker opens after 5 consecutive failures, half-open after 30 s |
| `infrastructure/ratelimit.py` | Rate limiting | Token buckets in Redis (shared) or in process; falls back to per-instance limits if Redis fails |
| `infrastructure/redis_keyspace.py` | Redis tools reader | Read commands only (`SCAN`, `TYPE`, `TTL`, `STRLEN`/size, `GET`, `HSCAN`, `LRANGE`, `XRANGE`, `PING`, `INFO`); ≤ 10 scan calls per tool call; a span per call |
| `infrastructure/observability.py` | Metrics and tracing | Prometheus registry; OpenTelemetry when `OTEL_EXPORTER_OTLP_ENDPOINT` is set |
| `infrastructure/logging_setup.py` | JSON logs | Redaction of sensitive keys, 200-char truncation, request ID on every record |
| `infrastructure/request_context.py` | Correlation | Request ID context variable; accepted IDs match `^[A-Za-z0-9._:-]{8,128}$` |
| `interface/mcp_tools.py` | Catalog and voice tools, health and metrics routes | Pydantic input and output models, output cap, error mapping |
| `interface/redis_tools.py` | Redis tools | Registered only when enabled |
| `interface/prompts_resources.py` | Prompts and resources | ADR 0008 |
| `interface/strict_server.py` | Strict argument handling | `additionalProperties: false` behaviour |
| `interface/http_middleware.py` | HTTP guard | See §5.1 |
| `bootstrap.py` | Wiring | `build_app()`, server instructions, cache hints (`tools/list` 5 min, `public`), `main()` |

### 5.3 Extension points

| Change | Where |
|---|---|
| Connect a real database or API | New `ProductRepository` in `infrastructure/`; pass it in `bootstrap.build_app` |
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
| `/metrics` | GET | **No** (`deny all`) | Prometheus text format | Scraped on the container network |

**Request headers:** `Content-Type: application/json`, `Accept: application/json, text/event-stream`, `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` (2026-07-28), optional `X-Client-Id`, `X-Request-Id`, `traceparent`. **Response headers:** `x-request-id`; `Retry-After` on `429`.

### 6.2 MCP tools
All tools: annotations `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`; typed `outputSchema` with `structuredContent`; output capped at 20,000 characters; > 10 identical calls per client per minute rejected as a loop.

| Tool | Inputs | Output | Per-client limit | Latency budget |
|---|---|---|---|---|
| `search_products` | `query` (1–100), `category` (enum, opt.), `in_stock_only` (bool), `page` (1–1000), `page_size` (1–50) | `items[]`, `page`, `total`, `has_more`, `truncated`, `note` | 60/min | p95 < 300 ms |
| `get_product` | `sku` (`SKU-\d{4}`) | `sku`, `name`, `category`, `price`, `in_stock` | 120/min | p95 < 200 ms |
| `find_products` | `utterance` (1–300), `max_price` (> 0, opt.), `in_stock_only` (opt.), `category` (opt.) | `speak`, `items[]` (≤ 3: `sku`, `name`, `price`, `price_spoken`, `in_stock`), `more_available`, `understood` | 60/min | p95 < 300 ms |
| `redis_info` | none | `mode`, `key_prefix`, `max_results`, `connected`, `server_version`, `tools` | shared limit | live |
| `redis_scan_keys` | `pattern` (opt.), `cursor` (≥ 0) | `keys`, `next_cursor`, `truncated` | shared limit | live |
| `redis_key_info` | `key` | `type`, `ttl_s`, `size` | shared limit | live |
| `redis_get` | `key` | `value`, `binary`, `truncated`, `length`, `ttl_s` | shared limit | live |
| `redis_hgetall` | `key` | `fields`, `total_fields`, `truncated` | shared limit | live |
| `redis_lrange` | `key`, `start` (≥ 0), `count` (1–1000) | `items`, `start`, `length`, `truncated` | shared limit | live |
| `redis_xrange` | `key`, `start`, `end`, `count` (1–1000) | `entries`, `length`, `next_start` | shared limit | live |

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
| Product | `sku` (`SKU-dddd`), `name`, `category` (enum), `price`, `in_stock` | C4 (in-memory sample) | Static in v1 |
| Cached result | Query key → result or not-found | In-process LRU, per instance | 30 s, max 1,000 entries |
| Rate-limit bucket | Limiter + client key (+ tool) → tokens | C5 Redis, or in process | Rolling minute |
| Loop fingerprint | Client + tool + argument hash → count | Per instance | Rolling minute |
| Quota counter | Calls today | In process | Resets 00:00 UTC |
| Redis tools data | Whatever the developer's Redis holds | C6 (not owned by this system) | Not stored by the server |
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
| Secrets (Redis URLs with passwords, API keys) | **Secret** | No | Never |

**Redaction** ([logging_setup.py](../src/mcp_server/infrastructure/logging_setup.py)): keys `password`, `token`, `secret`, `api_key`, `authorization`, `email`, `phone` become `[REDACTED]`; strings over 200 characters are truncated; tool results are never logged. New fields that may hold personal data must be added to `REDACT_KEYS` in the same change.

**Retention** (to confirm with the platform team): logs 30 days, metrics 13 months, traces 7 days.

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
| | `MCP_TOOL_RATE_LIMITS` | `search_products=60,get_product=120,find_products=60` | Per client |
| | `MCP_LOOP_MAX_REPEATS_PER_MIN` | `10` | 0 disables |
| | `MCP_MAX_CONCURRENCY` | `64` | Per instance |
| | `MCP_MAX_OUTPUT_CHARS` | `20000` | |
| | `MCP_DOWNSTREAM_TIMEOUT_S` | `10` | |
| | `MCP_DOWNSTREAM_DAILY_QUOTA` | `0` (off) | Set before connecting a paid API |
| Cache | `MCP_CACHE_TTL_S` | `30` | 0 disables |
| | `MCP_CACHE_MAX_ENTRIES` | `1000` | |
| Shared state | `MCP_REDIS_URL` | empty | Required with 2+ instances |
| Voice | `MCP_VOICE_TOOLS_ENABLED` | `true` | |
| Redis tools | `MCP_REDIS_TOOLS_ENABLED` | `false` | Read [T13](threat-model.md) first |
| | `MCP_REDIS_TOOLS_URL` | `redis://localhost:6379/0` | `redis://` or `rediss://`; must differ from `MCP_REDIS_URL` |
| | `MCP_REDIS_TOOLS_MODE` | `readonly` | `readwrite` refused until Phase 4 |
| | `MCP_REDIS_TOOLS_KEY_PREFIX` | empty | No glob characters |
| | `MCP_REDIS_TOOLS_MAX_RESULTS` | `100` | ≥ 1 |
| Observability | `MCP_LOG_LEVEL` | `INFO` | |
| | `OTEL_EXPORTER_OTLP_ENDPOINT` | empty | Tracing off when empty |
| | `OTEL_SERVICE_NAME` | `mcp-server` | |
| Evals only | `ANTHROPIC_API_KEY` | empty | Not used by the server |

**Startup validation:** semver version; Redis tools URL scheme, mode, prefix and max results; and the Redis tools target must not be the rate-limit store (host, port and database compared, credentials ignored).

---

## 9. Security design and threat model
This section is the input for threat modeling. [tm.py](threat-modeling/tm.py) encodes §9.1 to §9.3 with the same IDs.

### 9.1 Components

| ID | Component | Type | Runs as / where | Notes |
|---|---|---|---|---|
| C1 | MCP client (agent, IDE, Postman) | External entity | Internal network | Untrusted; may be driven by a prompt-injected LLM |
| C2 | nginx edge | Process | Container, port 8080 (VM: fixed IP 172.28.0.10) | Sets `X-Forwarded-For`, passes or mints `X-Request-Id`, 1 MB cap, denies `/metrics`, re-resolves replicas every 10 s |
| C3 | MCP server (×N) | Process | Container, UID 10001, read-only root FS, port 8000 | Python 3.13, MCP SDK, Uvicorn; stateless |
| C4 | Catalog repository | Data store | In process (v1) | Read-only; cache, budget and resilience decorators |
| C5 | Rate-limit Redis | Data store | Redis 7, no persistence | Never reachable by tools |
| C6 | Redis tools target | Data store | Developer or team Redis | **Opt-in**; read-only; prefix-scoped; capped |
| C7 | Prometheus | Process | Container, `127.0.0.1:9090` | Scrapes each replica directly; loads alert rules |
| C8 | Grafana | Process | Container, `127.0.0.1:3000` | Anonymous Viewer |
| C9 | OTLP collector | External entity | Platform | When `OTEL_EXPORTER_OTLP_ENDPOINT` is set |
| C10 | Log sink | Data store | Platform (stdout; VM: json-file 20 MB × 5) | Redacted JSON; 30 days |
| C11 | Secret manager | External entity | Platform | Injects environment variables |
| C12 | GitHub Actions CI | Process | GitHub runner | Lint, tests, lock check, `pip-audit`, image build, smoke test |
| C13 | PyPI, Docker Hub, GHCR | External entity | Internet | Hash- and digest-pinned inputs; GHCR holds deploy images |
| C14 | LLM provider (evals only) | External entity | Anthropic API | `evals/run_evals.py` only; never at runtime |

### 9.2 Trust boundaries

| ID | Boundary | Between | What crosses it |
|---|---|---|---|
| TB1 | Internal network edge | C1 ↔ C2 | Every MCP request; no auth |
| TB2 | Container network | C2 ↔ C3, C3 ↔ C5, C7 → C3, C8 → C7 | Proxied requests, counters, scrapes |
| TB3 | Developer data | C3 ↔ C6 | Possibly sensitive Redis data |
| TB4 | Platform services | C3 → C9, C10; C11 → C3 | Traces, logs, secrets |
| TB5 | Supply chain | C13 → C12 → image → host | Dependencies, base image, Actions, deploy image |
| TB6 | Model context | Tool results → C1's LLM | Data a model may treat as instructions |

### 9.3 Data flows

| ID | From → To | Protocol | Data | Classification | Boundary |
|---|---|---|---|---|---|
| DF1 | C1 → C2 | HTTPS POST `/mcp`, TLS at ingress | Calls, arguments, headers | Internal | TB1 |
| DF2 | C2 → C1 | HTTPS (JSON) | Results, errors, 4xx/5xx | Internal (Redis: sensitive) | TB1, TB6 |
| DF3 | C2 → C3 | HTTP/1.1 keepalive | DF1 + `X-Forwarded-For` | Internal | TB2 |
| DF4 | C3 → C4 | In process | Queries and results | Internal | none |
| DF5 | C3 ↔ C5 | Redis | Counters | Internal | TB2 |
| DF6 | C3 ↔ C6 | Redis (`redis://`/`rediss://`) | Read commands and values | **Sensitive** | TB3 |
| DF7 | C7 → C3 | HTTP `/metrics` | Metrics | Internal | TB2 |
| DF8 | C3 → C9 | OTLP/HTTP | Spans, no argument values | Internal | TB4 |
| DF9 | C3 → C10 | stdout | Redacted logs | Internal | TB4 |
| DF10 | C11 → C3 | Environment | Redis URLs, quotas, endpoints | **Secret** | TB4 |
| DF11 | C13 → C12 | HTTPS | Pinned packages and base image | Public | TB5 |
| DF12 | C8 → C7 | HTTP | PromQL | Internal | TB2 |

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
  subgraph TB5["Supply chain (TB5)"]
    C13[PyPI / registries]
    C12[GitHub Actions]
  end
  C1 -- DF1 --> C2
  C2 -- DF2 --> C1
  C2 -- DF3 --> C3
  C3 -- DF4 --> C4
  C3 <-- DF5 --> C5
  C3 <-- DF6 read-only --> C6
  C7 -- DF7 --> C3
  C8 -- DF12 --> C7
  C3 -- DF8 --> C9
  C3 -- DF9 --> C10
  C11 -- DF10 --> C3
  C13 -- DF11 --> C12
```

### 9.4 Assets

| Asset | Where | Confidentiality | Integrity | Availability |
|---|---|---|---|---|
| Catalog data | C4 | Low | Medium | Medium |
| Redis tools target data | C6 | **High** | High | Low |
| Rate-limit counters | C5 | Low | Medium | Medium (falls back to local) |
| Credentials and API keys | DF10, CI secrets | **High** | High | Medium |
| Logs and traces | C9, C10 | Medium | Medium | Low |
| Image and lock files | GHCR, repo | Low | **High** | Medium |
| Availability and downstream budget | C3 | n/a | n/a | High |

### 9.5 STRIDE summary

| STRIDE | Main exposure | Controls | Threats |
|---|---|---|---|
| Spoofing | No auth; spoofed `X-Client-Id` or `X-Forwarded-For` | Internal-only; client key = IP + ID; trusted proxies only; global limit | T1, T8 |
| Tampering | Unencrypted internal traffic; supply chain | Container network; `rediss://`; hashes, digests, SHA-pinned Actions | T10, T16 |
| Repudiation | No user identity | Request IDs end to end; access and tool logs | T12 |
| Information disclosure | Redis data; errors; logs; DNS rebinding | Opt-in, prefix, caps; generic errors; redaction; Host/Origin checks | T2, T6, T7, T13, T17 |
| Denial of service | Floods, agent loops, big payloads, cost | Token buckets, loop detection, body cap, concurrency, quota, cache, circuit breaker | T3, T4, T9, T11 |
| Elevation of privilege | Prompt injection leading to harmful actions | Read-only tools only; structured output; prompts say "treat values as data" | T5, T14, T15 |

### 9.6 Security controls

| Area | Control | Where |
|---|---|---|
| Network | Internal-only ingress; default bind `127.0.0.1`; `/metrics` denied at edge; observability bound to loopback | ADR 0001, `deploy/` |
| DNS rebinding | Host and Origin validation | SDK, `MCP_ALLOWED_HOSTS`, `MCP_ALLOWED_ORIGINS` |
| Client identity | `X-Forwarded-For` only from `MCP_TRUSTED_PROXIES` (VM: exact nginx IP) | `http_middleware.py`, `docker-compose.vm.yml` |
| Abuse and cost | Token buckets, loop detection, concurrency cap, daily quota, cache | middleware, `ratelimit.py`, decorators |
| Input | Strict schemas, unknown arguments rejected, patterns and ranges, body cap | `strict_server.py`, `mcp_tools.py` |
| Output | 20,000-char cap, pagination, structured data, Redis element cut at 1,000 chars | `mcp_tools.py`, `keyspace_service.py` |
| Redis tools | Opt-in; read commands only; `readwrite` refused; prefix without globs, re-filtered; `SCAN` not `KEYS`; isolated from rate-limit store | `config.py`, ADR 0007 |
| Errors | Generic messages; stack traces only in logs | `mcp_tools.py` |
| Logging | Redaction, truncation, no results, validated request IDs | `logging_setup.py`, `request_context.py` |
| Resilience | Timeout, retries, circuit breaker | `resilience.py` |
| Container | Non-root, read-only root FS, tmpfs `/tmp`, healthcheck, restart policy | `Dockerfile`, compose files |
| Supply chain | See §14 | `.github/`, lock files |

### 9.7 Threat register
Authoritative list: [threat-model.md](threat-model.md).

| # | Threat | Status |
|---|---|---|
| T1 | Anyone on the network calls any tool | Controlled (internal, read-only) |
| T2 | DNS rebinding | ✅ |
| T3 | Floods and runaway agents | ✅ shared limits |
| T4 | Oversized or malformed payloads | ✅ |
| T5 | Prompt injection via returned data | Partial |
| T6 | Internals leaked in errors | ✅ |
| T7 | Sensitive data in logs | ✅ |
| T8 | Client-ID spoofing | Accepted until auth |
| T9 | Downstream cost abuse | ✅ control ready |
| T10 | Compromised dependency or build input | ✅ (residual: malicious accepted update) |
| T11 | Agent loop | ✅ |
| T12 | Log or header injection via request ID | ✅ |
| T13 | Redis tools expose a developer Redis | Accepted while internal |
| T14 | Prompt injection via Redis values | Partial |
| T15 | Voice tool free text | ✅ controls |
| T16 | Unencrypted internal traffic | Accepted while internal |
| T17 | Grafana without login | Mitigated: login required, admin password from `.env` |

---

## 10. Error handling

| Raised in | Error | Client sees |
|---|---|---|
| Application | `ProductNotFound` | `isError: true`, "…Use search_products to find valid SKUs." |
| Infrastructure | `DownstreamUnavailable` (timeout, connection, circuit open) | `isError: true`, "…temporarily unavailable. Retry in a few seconds." (voice: spoken wording) |
| Application | `QuotaExceeded` | `isError: true`, "Daily catalog capacity has been reached…" |
| Application | `KeyNotFound`, `WrongKeyType`, `KeyOutsidePrefix` | `isError: true`, naming the right tool or prefix |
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
| CI `image` job | `docker build` → run container → `/healthz` and `/readyz` smoke test |
| Pinning | Actions by commit SHA; base image by digest |
| Updates | Dependabot PRs (pip, Actions, Docker); read changelogs before merging |
| Repository | CODEOWNERS; branch protection on `main` requiring `CI / test` and `CI / image`; secret scanning; private vulnerability reporting ([SECURITY.md](../SECURITY.md)) |
| Versioning | SemVer from `pyproject.toml`; [CHANGELOG.md](../CHANGELOG.md); release checklist in [versioning.md](versioning.md) |
| Not yet built | Push to registry and deploy steps in CI (waiting for hosting decision) |

---

## 15. Testing and verification

| Suite | Covers |
|---|---|
| `test_architecture.py` | Layer import rules |
| `test_interface.py` | Tool contract (`tools/list` snapshot), MCP 2026-07-28 conformance, guard behaviour, errors |
| `test_application.py` | Use-case rules |
| `test_infrastructure.py` | Repositories, resilience, rate limiter |
| `test_phase3.py` | Cache, quota, per-tool limits, loop detection, request IDs |
| `test_redis_tools.py`, `test_redis_tools_config.py` | Redis tools, prefix escape, caps, config validation, store isolation |
| `test_voice_search.py` | Spoken numbers, price and stock cues, fuzzy matching |
| `test_tracing.py` | Span parenting and attributes |
| `test_evals_dataset.py` | Eval cases valid against live schemas |
| Model evals | `evals/cases.jsonl` (19) and `evals/redis_cases.jsonl` (9); deterministic grader; 90% threshold; paid, run per release |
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
| [0001](decisions/0001-exposure-and-auth.md) | Internal-only exposure, no auth at launch, read-only until Phase 4 | Accepted |
| [0002](decisions/0002-stateless-transport.md) | Stateless Streamable HTTP with JSON responses | Accepted |
| [0003](decisions/0003-stack-and-hosting.md) | Python MCP SDK 2.x, containerized; hosting open | Accepted (hosting open) |
| [0004](decisions/0004-clean-architecture.md) | Clean layered architecture | Accepted |
| [0005](decisions/0005-mcp-2026-07-28.md) | MCP 2026-07-28, dual-era | Accepted |
| [0006](decisions/0006-phase3-scope.md) | Phase 3: cache, abuse controls, evals | Accepted |
| [0007](decisions/0007-redis-tools.md) | Redis tools: typed, read-only, isolated, opt-in | Accepted |
| [0008](decisions/0008-prompts-and-resources.md) | Prompts and resources | Accepted |
| [0009](decisions/0009-docker-vm-rolling-deploy.md) | Rolling deploy on a single Docker VM | Accepted |
| [0010](decisions/0010-shared-observability-stack.md) | One shared observability stack for all MCP servers | Accepted |

---

## 18. Risks, open issues and roadmap

### 18.1 Accepted risks
- **No authentication (T1, T8, T13).** Accepted until Phase 4.
- **Redis tools expose a developer Redis (T13).** Enable only where everyone on the network may read it.
- **Prompt injection (T5, T14, T15).** Reduced, not eliminated; read-only tools limit the damage.
- **Unencrypted internal traffic (T16).** Use `rediss://` for sensitive targets.
- **Shared Grafana admin account (T17).** Login is required; add per-person accounts or SSO before wider use.
- **Stale data up to 30 s** from the cache.

### 18.2 Open issues

| Issue | Owner |
|---|---|
| Hosting target and CI deploy steps | Phase 0 |
| Traffic shape: is 1,000/min average or peak? | Phase 0 |
| Named service owner and on-call | Before production |
| 2 weeks of production SLOs | Phase 2 exit |
| First paid eval runs (catalog and Redis) | Phase 3 |
| Quota counter is per instance; move to Redis if a paid API bills across instances | When a paid API connects |

### 18.3 Roadmap ([mcp-server-roadmap.md](mcp-server-roadmap.md))

| Phase | Theme | Status |
|---|---|---|
| 0 | Decide | Mostly done (hosting, traffic shape open) |
| 1 | Minimal safe server | Done (0.1.0) |
| 2 | Production launch | In progress |
| 3 | Quality and scale | Mostly done (evals pending) |
| 4 | Trust: OAuth 2.1, per-user limits, write tools, Redis `readwrite` | Planned. **Requires updating §2.3, §9, threat-model.md and tm.py in the same change.** |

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
