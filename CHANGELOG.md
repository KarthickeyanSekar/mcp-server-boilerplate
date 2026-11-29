# Changelog

All notable changes are listed here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/) (see [docs/versioning.md](docs/versioning.md)).

## [Unreleased]

## [0.11.1] - 2026-11-29
Rolling deploys with background jobs in flight, and version tags on images. No tool or schema changes.

### Fixed
- **Background jobs no longer look "pending" forever after a deploy.** Uvicorn drains HTTP requests, not background jobs, so a job on a replica stopped by `deploy/vm/deploy.sh` kept reading "still looking" on the new replica until its 5-minute TTL, then "not found". Now shutdown gives running jobs `MCP_JOB_DRAIN_S` (default 15 s) to finish and marks the rest `failed` ("try again"). A job lease (job timeout + 5 s) does the same for replicas that die without a clean stop. New setting `MCP_JOB_DRAIN_S`

### Changed
- CI tags the published image `:<version>` on the first `main` build of each version; an existing version tag is never moved

## [0.11.0] - 2026-11-29
Release safety and developer tooling: the tool surface is pinned by a schema snapshot, plus a VM deployment checklist and an MCP Inspector config. No tool or schema changes. Outstanding release checks: paid catalog eval rerun (descriptions changed in 0.7.0 to 0.10.0), load test, rolling deploy with jobs in flight.

### Added
- Tool schema snapshot gate ([decision 0015](docs/decisions/0015-tool-schema-snapshot.md)): `tests/snapshots/*.json` pins the `tools/list` surface in three configurations: default, read-only Redis tools, and Redis writes as an authenticated client. Breaking changes (a tool removed, an argument removed or narrowed or made required, an output field dropped, `readOnlyHint` lost) fail with versioning guidance; other changes fail until you regenerate the snapshot with `python -m tests.update_tool_snapshots`; description-only changes pass with a warning to rerun the paid evals
- VM deployment checklist (`docs/vm-deployment-checklist.md`): first deploy of the published image to the Docker VM, from VM setup and `.env` through the Deploy workflow, verification, monitoring and rollback
- `mcp-inspector.json` and a README section, "Testing with MCP Inspector": open the local server or the Docker stack in MCP Inspector 2.x, web UI or CLI, with one command. The config sets `protocolEra: "modern"`, so Inspector tests the 2026-07-28 protocol instead of falling back to legacy

### Changed
- SDD (revision 1.3) and the pytm model cover voice state, third-party APIs and the snapshot gate: component C18, boundary TB9, data flows DF18 to DF20, threats T21 and T22, new modules, tools, settings and metrics

### Fixed
- Runbook gave the VM `.env` path as `/opt/mcp-server/deploy/.env`; compose reads `/opt/mcp-server/.env`, and a misplaced file was silently ignored. Also corrected: Prometheus can't yet scrape the VM from another host (decision 0010)

## [0.10.0] - 2026-11-29
Slow and third-party downstreams, generalized ([voice spec](docs/specs/voice-ready-server.md) 0.10.0, [decision 0014](docs/decisions/0014-downstream-http-and-deferred-tools.md)). Additive: new tool `get_job_result`; `cancel_find` stops any job; new optional settings. Outstanding release checks: paid catalog eval rerun, load test, rolling deploy with jobs in flight.

### Added
- **Slow and third-party downstreams** ([decision 0014](docs/decisions/0014-downstream-http-and-deferred-tools.md), [guide](docs/slow-downstreams.md)): `DownstreamHttpClient`, one client for any JSON API. It handles timeouts, retries on timeouts, 429 and 5xx (idempotent requests only), a circuit breaker, OAuth2 client-credentials tokens and an optional daily quota. Errors are mapped to `DownstreamUnavailable`, `DownstreamRejected` and `DownstreamQuotaExceeded`. New metrics `mcp_downstream_http_total`, `mcp_downstream_http_seconds` and `mcp_background_jobs_total`. `HttpProductRepository` example adapter, enabled with `MCP_CATALOG_API_URL` (+ optional `MCP_CATALOG_API_TOKEN_URL`, `_CLIENT_ID`, `_CLIENT_SECRET`). Any tool can now be deferred: `DeferredJobs` + `MCP_TOOL_DEADLINES` return a `job_id` past the tool's deadline. New tool `get_job_result` reads any job; `cancel_find` now stops any job. `httpx2` declared as a direct dependency (pins unchanged). Threat T22. Tool descriptions changed: rerun the paid catalog evals before release

## [0.9.0] - 2026-11-29
Voice follow-ups ([voice spec](docs/specs/voice-ready-server.md) 0.9.0: R5, R6, R10). Additive: new tools `get_find_result`, `cancel_find`, `describe_match`; `find_products` gains optional `job_id` and `result_id`. Outstanding release checks: paid catalog eval rerun, load test, rolling deploy with jobs in flight.

### Added
- **Voice follow-ups** ([decision 0013](docs/decisions/0013-voice-short-lived-state.md), [voice spec](docs/specs/voice-ready-server.md) R5, R6, R10): a `find_products` search that misses the deadline keeps running in the background and returns `job_id`; new tools `get_find_result` and `cancel_find`. Answers with items carry `result_id`; new tool `describe_match` answers "tell me about the second one" without searching again. State is short-lived (`MCP_VOICE_RESULT_TTL_S`, 5 min), bound to the caller, and kept in `MCP_REDIS_URL` when set so any replica can answer. New settings `MCP_VOICE_RESULT_TTL_S`, `MCP_VOICE_JOB_TIMEOUT_S`, `MCP_VOICE_MAX_JOBS`; per-tool limits for the new tools; threat T21. `cancel_find` is the first tool with `readOnlyHint: false` (it changes only the caller's own search). Tool descriptions changed: rerun the paid catalog evals before release

## [0.8.0] - 2026-11-29
Voice P0, stateless ([voice spec](docs/specs/voice-ready-server.md) 0.8.0: R4). Additive: `find_products` gains the optional `timed_out` output field. R8 freshness fields are deferred until the cache reports hit or miss.

### Added
- **Voice deadline** ([voice spec](docs/specs/voice-ready-server.md) R4): `find_products` stops waiting after `MCP_VOICE_DEADLINE_S` (default 1.5 s) and returns `timed_out: true` with a spoken offer to try again, so a slow catalog never leaves a caller in silence. Counted as `timed_out` in `mcp_voice_outcomes_total`

## [0.7.0] - 2026-11-29
Phase 4 (trust): OAuth 2.1 resource server and guarded Redis writes, both off by default. Voice measurement and clarification ([voice spec](docs/specs/voice-ready-server.md) 0.7.0: R2, R12). CI/CD to GHCR and the Docker VM, shared observability stack. Nothing breaking in the tool API: new tools are opt-in and `find_products` gains optional output fields. Remaining: Phase 2 owner and on-call, 2 weeks of SLOs in production; Phase 3 first paid eval runs (catalog and Redis suites); paid catalog evals rerun because the `find_products` description changed.

### Added
- **Voice clarification** ([voice spec](docs/specs/voice-ready-server.md) R2): `find_products` asks instead of guessing when a request is too vague (no product words, no match, or more than 3 matches across categories). New output fields `needs_clarification` and `options` (up to 4 categories); `items` is empty when clarifying. New metric `mcp_voice_outcomes_total{outcome=answered|clarified|no_match}`. Three voice eval cases, including a no-tool case. Tool description changed: rerun the paid catalog evals before release
- SDD and pytm threat model updated for Phase 4: OAuth 2.1 resource server, scopes, audit log, guarded Redis writes, CI/CD deploy (components C15 to C17, boundaries TB7 and TB8, data flows DF13 to DF17, threats T18 to T20)
- **Redis writes (`MCP_REDIS_TOOLS_MODE=readwrite`, needs auth):** `redis_set`, `redis_hset`, `redis_del` ([decision 0012](docs/decisions/0012-guarded-redis-writes.md)). One key per call, `redis:write` scope, key allow-list (`MCP_REDIS_TOOLS_WRITE_PATTERNS`), value cap, dry run first and apply only with a signed confirmation bound to the change, caller and previewed value; retries are idempotent; applied writes audited. New eval suite `--suite redis-writes`. 27 new tests
- **Authentication (Phase 4, off by default):** OAuth 2.1 resource server per the MCP authorization spec ([decision 0011](docs/decisions/0011-oauth-resource-server.md)). JWT access tokens validated against the issuer's JWKS (asymmetric algorithms, exact issuer, audience bound to `MCP_AUTH_RESOURCE_URL`); protected resource metadata at `/.well-known/oauth-protected-resource`; `WWW-Authenticate` challenges; scopes per request (`catalog:read`, `redis:read`, `redis:write`); rate limits keyed on the user; `mcp_server.audit` log. Staged rollout with `MCP_AUTH_MODE=off|optional|required`. 31 new tests
- CI/CD: CI publishes every green `main` build to GHCR (`ghcr.io/<owner>/mcp-server:<short-sha>`, `:main`); new `Deploy` workflow rolls it out to the Docker VM over SSH (pinned host key, short-lived pull token, `production` environment). Manual runs deploy or roll back to any tag
- Zero-downtime rolling deploy on a single Docker VM: `deploy/vm/deploy.sh <tag>` and `deploy/vm/docker-compose.vm.yml` ([decision 0009](docs/decisions/0009-docker-vm-rolling-deploy.md)). Images from GHCR, automatic rollback if new replicas fail health checks; nginx re-resolves replicas through Docker DNS
- Rate-limit Redis monitoring: a `redis-exporter` in each server stack, `redis` scrape jobs in the shared Prometheus (`targets/redis/*.yml`), `MCPRateLimitRedisDown` and `MCPRedisExporterDown` alerts, and Redis up and memory panels on the dashboard ([runbook](docs/runbook.md#rate-limit-redis-down))
- Software design document (`docs/software-design-document.md`) and an OWASP pytm model (`docs/threat-modeling/tm.py`) for threat-modeling reviews and tools. `find_products` added to the tool catalog; threats T15 (voice input), T16 (unencrypted internal traffic) and T17 (anonymous Grafana) added to the threat model
- Traffic dashboard: Grafana `deploy/observability/grafana/dashboards/mcp-traffic.json` (by tool, rejections, latency, cache, quota). Traffic by client from the access logs ([runbook](docs/runbook.md#dashboard))
- Shared observability stack `deploy/observability/` ([decision 0010](docs/decisions/0010-shared-observability-stack.md)): one Prometheus and Grafana for every MCP server instead of one per server. Servers are added as scrape targets in `targets/*.yml` (no restart) with a `service` label; the dashboard gets an **MCP server** filter and alerts fire per server and name it. `docker-compose.local.yml` keeps the one-laptop setup
- `CLAUDE.md`: project rules and coding standards for Claude Code
- Licensed under Apache 2.0 (`LICENSE`; `license = "Apache-2.0"` in `pyproject.toml`)
- **Voice-first `find_products` tool** (on by default: `MCP_VOICE_TOOLS_ENABLED`): takes the user's words as spoken, understands spoken numbers and price limits ("under twenty five bucks"), stock intent and misheard names (fuzzy matching), and answers in one call with a read-aloud `speak` sentence, at most 3 items and spoken prices. Errors are worded to be spoken. Per-tool rate limit of 60/min. 3 voice eval cases, 15 new tests (100 total)

### Changed
- Grafana in `deploy/observability/` now requires a login (threat T17): anonymous access and sign-up are off, and the admin password comes from `deploy/observability/.env` (`GF_ADMIN_PASSWORD`; compose refuses to start without it). Grafana keeps its data in a volume, so added accounts survive restarts
- The `observability` compose profile is removed from `deploy/docker-compose.yml`, and `deploy/vm/deploy.sh` no longer starts Prometheus or Grafana; run `deploy/observability/` instead
- Ruff linting (`ruff check .`) in CI and the dev dependencies; existing findings fixed, including exception chaining in tool error mapping
- Lock files renamed to `requirements.lock.txt` and `requirements-dev.lock.txt` so Dependabot can read them (its pip graph job could not open `.lock` files)

### Fixed
- Rolling deploys no longer drop requests: nginx retries a failed or cut-off request on another replica (`non_idempotent`, safe because reads are read-only and the Redis writes are idempotent; 4 tries; `max_fails=0`), and old replicas are stopped in place instead of being disconnected from the network, which hung their in-flight requests
- `MCPInstanceDown` alert matched `job="mcp-server"`, which no scrape job used, so it could never fire
- Compose project is named `mcp-server` (containers `mcp-server-*`, image `mcp-server:local`) instead of taking the folder name `deploy`

## [0.6.0] - 2026-11-29
Redis tools, prompts and resources. Nothing breaking: the Redis tools are off by default, so the default tool list is unchanged.

### Added
- **Redis tools** (opt-in: `MCP_REDIS_TOOLS_ENABLED=true`; [decision 0007](docs/decisions/0007-redis-tools.md)): `redis_info`, `redis_scan_keys`, `redis_key_info`, `redis_get`, `redis_hgetall`, `redis_lrange`, `redis_xrange`. Read-only, confined to the key prefix, capped, with errors that name the right tool. Each Redis call has a trace span.
- **MCP prompts and resources** ([decision 0008](docs/decisions/0008-prompts-and-resources.md)): `catalog://categories` and `find_product` always; `redis://keys/{key}` and `debug_redis_key` with the Redis tools
- Threats T13 (network exposure of the Redis tools) and T14 (prompt injection through Redis values)
- **Redis eval suite**: 9 cases in `evals/redis_cases.jsonl` (2 where no tool should be called); run with `python evals/run_evals.py --suite redis`. Offline validation runs in CI.
- VS Code launch configuration "MCP server (with Redis tools)"
- 22 new tests

### Changed
- `docs/architecture.md` covers the Redis layers, prompts and resources, strict validation and tracing

## [0.5.0] - 2026-11-29
Strict tool arguments, runtime version settings, and the config for Redis tools ([decision 0007](docs/decisions/0007-redis-tools.md)).

### Breaking
- **Tool calls with unknown arguments are now rejected** with `isError: true`, naming the unexpected and allowed arguments. They used to be ignored without notice. Every tool's input schema now publishes `additionalProperties: false`.
- **Validation error text changed**: `Invalid arguments for <tool>: <field>: <rule>. Fix the arguments and call the tool again.` It no longer includes Pydantic's raw output, model names or the rejected values.

### Added
- `MCP_SERVICE_VERSION` (defaults to `pyproject.toml`; must be semver) and `MCP_BUILD_ID`, reported in MCP `serverInfo`, on `/healthz` and as OpenTelemetry `service.version`. The Dockerfile takes `--build-arg MCP_BUILD_ID`.
- Redis tools config (`MCP_REDIS_TOOLS_URL`, `_MODE`, `_KEY_PREFIX`, `_MAX_RESULTS`), checked at startup. `readwrite` is rejected until Phase 4, and the server refuses to start if the tools Redis is the rate-limit Redis. The tools themselves are not built yet.
- **Tracing covers the whole request**: a server span per HTTP request continues the client's trace from `traceparent`, tool spans are its children, and each downstream call has its own span (`downstream.search`, `downstream.get`). Cache hits make no downstream span.
- **Supply-chain controls (threat T10)**: `requirements.lock` and `requirements-dev.lock` with exact versions and hashes, installed with `--require-hashes` in CI and the image; CI fails on a stale lock; base image pinned by digest; Actions pinned by commit SHA; Dependabot for pip, Docker and Actions. How to update: [runbook](docs/runbook.md#update-dependencies-lock-files).
- 20 new tests (67 total)

### Changed
- `requirements.txt` now just points at `requirements-dev.lock`

### Fixed
- Tracing ignored `OTEL_SERVICE_NAME`; it is now respected (default `mcp-server`)

## [0.4.0] - 2026-11-29
Roadmap **Phase 3 (quality and scale)** ([decision 0006](docs/decisions/0006-phase3-scope.md)).

### Added
- **Response cache** for read-only tools: TTL + LRU, 30 s / 1,000 entries (`MCP_CACHE_TTL_S`, `MCP_CACHE_MAX_ENTRIES`); caches not-found results too
- **Per-tool rate limits** per client (`MCP_TOOL_RATE_LIMITS`, default `search_products=60,get_product=120`)
- **Runaway agent-loop detection**: same client + tool + arguments over `MCP_LOOP_MAX_REPEATS_PER_MIN` (10) → `429` with a stop message
- **Daily downstream quota** (`MCP_DOWNSTREAM_DAILY_QUOTA`, off by default) returning an actionable tool error when exhausted
- **Request ID correlation**: a valid caller `X-Request-Id` is reused, otherwise one is minted (by nginx or the app); it is on every log line, trace span and the response header. nginx now logs it (`rid=`).
- **Model eval set**: 16 cases (`evals/cases.jsonl`), runner (`evals/run_evals.py`, `claude-opus-5-5`, 90% threshold, refusal fallback enabled), offline validation tests
- Metrics: `mcp_cache_events_total`, `mcp_agent_loops_detected_total`, `mcp_downstream_quota_used`, `mcp_downstream_quota_limit`, `mcp_downstream_quota_rejected_total`
- Alerts: agent loop detected, quota at 80%, quota exhausted
- Runbook sections: agent loops, quota, WAF/gateway setup, model evals
- 12 new tests (47 total)

### Changed
- `mcp_rate_limited_total` gained a `tool` label value
- Tools take an optional MCP `Context` (not visible in tool schemas)

Tool names, input schemas and output schemas are unchanged.

## [0.3.0] - 2026-11-29
Conformance with **MCP specification 2026-07-28** ([decision 0005](docs/decisions/0005-mcp-2026-07-28.md)).

### Added
- Tools publish an `outputSchema` and return `structuredContent`, plus a serialized JSON text block
- Cache hints on `tools/list` and `server/discover`: `ttlMs: 300000`, `cacheScope: "public"`
- Check that the `MCP-Protocol-Version` header matches the `_meta` envelope in both directions (`400`, `-32020`)
- 10 conformance tests: `server/discover`, cache hints, structured output, header mismatches, `ping` removed, `405` on GET/DELETE, no session ID, legacy-era client (35 tests total)
- Load test passed on the compose stack: 378 req/s, p95 4 ms, 0 errors; Redis rate limit confirmed shared across instances

### Changed
- `listChanged` is now `false` (no `subscriptions/listen` stream is served)
- Load test sends 2026-07-28 requests (`_meta` envelope, `Mcp-Method`, `Mcp-Name`)
- Version is read from `pyproject.toml` (single source of truth)

### Breaking
- `GET` and `DELETE` on `/mcp` return `405 Allow: POST`. Clients that opened the deprecated GET SSE stream must stop doing so.

Tool names and input schemas are unchanged.

## [0.2.0] - 2026-11-29
Roadmap **Phase 2 (production launch)**, in progress.

### Added
- **Clean architecture:** `domain`, `application`, `infrastructure`, `interface` layers and a `bootstrap.py` composition root ([docs/architecture.md](docs/architecture.md), [decision 0004](docs/decisions/0004-clean-architecture.md))
- Architecture test that fails the build if a layer imports something it shouldn't
- **Shared rate limiting in Redis** (`MCP_REDIS_URL`) using an atomic Lua token bucket; falls back to per-instance limits if Redis is down
- **Per-instance concurrency limit** (`MCP_MAX_CONCURRENCY`, default 64), returning `503` with `Retry-After`
- **Resilience:** retries with exponential backoff and full jitter, and a circuit breaker, wrapped around the repository
- **Prometheus metrics** at `/metrics`: HTTP and tool counts and latency, 429s, 503s, in-flight requests, circuit state
- **OpenTelemetry tracing** of tool calls, on when `OTEL_EXPORTER_OTLP_ENDPOINT` is set
- Cancelled tool calls are logged with outcome `cancelled`
- `deploy/docker-compose.yml` (2 instances + Redis + nginx), `deploy/nginx.conf`, `deploy/prometheus-alerts.yml`
- Locust load test (`loadtest/locustfile.py`)
- GitHub Actions CI: tests, dependency audit, image build and container smoke test
- `.env.example` documenting every setting; `.dockerignore`; VS Code launch configurations
- Docs: [runbook](docs/runbook.md), [versioning policy](docs/versioning.md), this changelog

### Changed
- Entry point moved from `mcp_server.server:main` to `mcp_server.bootstrap:main` (the `mcp-server` command is unchanged)
- Downstream failures now return "temporarily unavailable, retry" instead of a generic timeout message
- Tests split by layer: 25 tests (was 10)

### Removed
- `mcp_server/server.py` and `mcp_server/catalog.py` (replaced by the layered modules)

Tool names and schemas are **unchanged** from 0.1.0.

## [0.1.0] - 2026-11-29
Roadmap **Phase 0 (decide)** and **Phase 1 (foundation)**.

### Added
- MCP server on Python SDK 2.x: stateless Streamable HTTP with JSON responses at `POST /mcp`
- Read-only tools `search_products` and `get_product` with strict schemas, pagination, output caps and actionable errors
- Host and Origin validation (DNS rebinding protection); missing Origin allowed for agent clients
- 1 MB request body limit; global and per-client rate limits returning `429` with `Retry-After`
- Structured JSON logs with redaction; `/healthz` and `/readyz`
- Dockerfile running as a non-root user
- Tests: tool contract, behaviour and abuse cases (10 tests)
- Docs: requirements, roadmap, tool catalog, threat model, data handling, decisions 0001–0003
