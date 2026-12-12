# MCP Server: Capability Roadmap

**Profile:** Python (MCP SDK 2.x, spec 2026-07-28) · Streamable HTTP · No auth at launch · ~1,000 req/min
**Date:** 2026-11-29
**Status:** Phase 0 mostly done (2 open: hosting target, traffic shape) · Phase 1 done (0.1.0) · Phase 2 in progress (0.3.0) · Phase 3 mostly done (0.4.0; first paid eval run pending) · Phase 4 mostly done (0.7.0; exposure review open) · Voice 0.7.0 to 0.10.0 released ([voice spec](specs/voice-ready-server.md))
**Companion doc:** [mcp-server-production-requirements.md](mcp-server-production-requirements.md) (section numbers below refer to it as "§")

---

## Releases

| Release | Date | Phases | Notes |
|---|---|---|---|
| [0.1.0](../CHANGELOG.md#010---2026-11-29) | 2026-11-29 | 0, 1 | Minimal safe server |
| [0.2.0](../CHANGELOG.md#020---2026-11-29) | 2026-11-29 | 2 (partial) | Clean architecture, Redis limits, metrics, resilience, CI |
| [0.3.0](../CHANGELOG.md#030---2026-11-29) | 2026-11-29 | 2 (partial) | MCP spec 2026-07-28 conformance, full load test passed |
| [0.4.0](../CHANGELOG.md#040---2026-11-29) | 2026-11-29 | 3 (mostly) | Caching, per-tool limits, loop detection, cost cap, request tracing, eval set |
| [0.5.0](../CHANGELOG.md#050---2026-11-29) | 2026-11-29 | 1 (fix), 2 (fix), 3 | Strict tool arguments (breaking), runtime version settings, Redis tools config, full tracing, hashed lock files |
| [0.6.0](../CHANGELOG.md#060---2026-11-29) | 2026-11-29 | 3 | Redis tools (opt-in), prompts and resources, Redis eval suite |
| [0.7.0](../CHANGELOG.md#070---2026-11-29) | 2026-11-29 | 4 (mostly), voice 0.7.0 | OAuth 2.1 resource server, guarded Redis writes, CI/CD to GHCR and the VM, shared observability, voice clarification (R2) and outcome metric (R12) |
| [0.8.0](../CHANGELOG.md#080---2026-11-29) | 2026-11-29 | voice 0.8.0 | `find_products` voice deadline with a spoken retry offer (R4) |
| [0.9.0](../CHANGELOG.md#090---2026-11-29) | 2026-11-29 | voice 0.9.0 | Background voice searches (`get_find_result`, `cancel_find`) and result handles (`describe_match`), short-lived owner-bound state in Redis ([decision 0013](decisions/0013-voice-short-lived-state.md)) |
| [0.10.0](../CHANGELOG.md#0100---2026-11-29) | 2026-11-29 | voice 0.10.0 | `DownstreamHttpClient` for any third-party API, `HttpProductRepository` example, deferred calls for any tool (`MCP_TOOL_DEADLINES`, `get_job_result`) ([decision 0014](decisions/0014-downstream-http-and-deferred-tools.md), [guide](slow-downstreams.md)) |
| [0.11.0](../CHANGELOG.md#0110---2026-11-29) | 2026-11-29 | release safety | Tool schema snapshot gate ([decision 0015](decisions/0015-tool-schema-snapshot.md)), VM deployment checklist, MCP Inspector config, SDD and pytm model updated |
| [0.11.1](../CHANGELOG.md#0111---2026-11-29) | 2026-11-29 | release safety | Background jobs drained or failed on shutdown, job lease for crashed replicas (`MCP_JOB_DRAIN_S`); CI tags images with the version |

See also: [architecture](architecture.md) · [runbook](runbook.md) · [versioning](versioning.md)

---

## Summary

| Phase | Theme | Outcome | Gate to exit |
|---|---|---|---|
| **0. Decide** | Answer the blocking questions | Scope and exposure locked | Tool catalog + exposure decision signed off |
| **1. Foundation** | Minimal safe server | 1–2 read-only tools running internally | Passes abuse tests, logs every call |
| **2. Production launch** | Scale, reliability, operations | Live at 1,000 req/min | Load test at 2× peak, SLOs met for 2 weeks |
| **3. Quality and scale** | Tool quality, cost, caching | Expanded tool set, measured model accuracy | Eval pass rate ≥ target, cost within budget |
| **4. Trust** | Authentication and wider exposure | OAuth 2.1, per-user limits, write tools possible | Auth live without breaking existing clients |

Phases are ordered by dependency, not by date. Add dates once the team size and Phase 0 answers are known.

---

## Phase 0: Decide (blocking)

Nothing else should start until these are answered. They decide whether large parts of §4 and §9 apply at all.

- [x] **Tool catalog v1:** name, purpose, input schema, read/write, latency budget, rate limit per tool (§12 Q1)
- [x] **Exposure decision:** internal network / localhost / public (§12 Q2). Recommendation: internal only.
- [x] **Transport decision:** stateless + JSON responses, no `GET /mcp` stream (recommended), or sessions in Redis + SSE
- [~] **Hosting target:** Kubernetes / ECS / Cloud Run / VM (§12 Q4). Docker VM with rolling deploys for the first internal environment ([decision 0009](decisions/0009-docker-vm-rolling-deploy.md)); managed platform still open
- [ ] **Traffic shape:** is 1,000/min the average or the peak? (§12 Q5)
- [x] **Clients:** who connects, and do they send an `Origin` header? (§12 Q6) — answered 2026-11-29: yes; allowed origins are configured per environment with `MCP_ALLOWED_ORIGINS`
- [x] **Threat model** (one page): no-auth abuse, prompt injection, data exposure, cost abuse
- [x] **Data-handling rules:** what counts as PII, what gets logged, retention period

**Exit:** decisions written down as short decision records in `docs/decisions/`.

---

## Phase 1: Foundation (minimal safe server)

Goal: the smallest server that is safe to run on the internal network.

**Server core**
- [x] FastMCP server with `stateless_http=True`, single `POST /mcp` endpoint (§2)
- [x] `MCP-Protocol-Version` handling; body size limit of 1 MB (§2)
- [x] `Origin` validation: reject unknown Origins, allow missing Origin for non-browser clients (§2)

**Tools**
- [x] 1–2 read-only, task-shaped tools from the catalog (§5)
- [x] Strict schemas (`additionalProperties: false`, enforced since 0.5.0), tool annotations, descriptions that say when to use the tool (§5)
- [x] Output size cap with truncation or pagination (§5)
- [x] Errors returned as `isError: true` with messages the model can act on; no stack traces (§7)

**Guardrails**
- [x] Rate limiting: global + per client key, `429` with `Retry-After` (§4)
- [x] Trust `X-Forwarded-For` only from the proxy (§4)
- [x] Timeout on every downstream call (§6)

**Visibility**
- [x] Structured JSON logs per tool call, with redaction per the data-handling rules (§8)
- [x] `/healthz` and `/readyz` (§6)

**Testing**
- [x] Unit tests per tool; contract test that snapshots the tool list and schemas (§10)
- [x] Integration test with an SDK client over Streamable HTTP (§10)
- [x] Abuse tests: oversized payloads, malformed JSON-RPC, bad Origin, rate-limit bypass (§10)

**Exit:** deployed to an internal environment; abuse tests pass; every call shows up in the logs.

---

## Phase 2: Production launch

Goal: run reliably at the target load with someone on call.

**Scale**
- [x] At least 2 stateless instances behind a load balancer (§3)
- [x] Rate limits moved to a shared store (Redis) or the gateway (§4)
- [x] Connection pooling to downstream services; per-instance concurrency limit (§3)
- [x] Load test at 2× peak (~340 req/s) with k6 or Locust (§3, §10) — 378 req/s, p95 4 ms, 0 errors (see runbook)

**Reliability**
- [x] Retries with backoff and jitter (idempotent calls only); circuit breakers (§6)
- [x] Handle `notifications/cancelled` so abandoned calls stop downstream work
- [x] Graceful shutdown that drains in-flight requests (§6)

**Operations**
- [x] Metrics: rate, errors, p50/p95/p99 per tool, 429 count (§8)
- [x] OpenTelemetry tracing to downstream services (§8) — full chain (client trace → HTTP → tool → downstream) since 0.5.0
- [x] Alerts: error rate > 2%, p95 over SLO, 429 spike, instance down (§8)
- [x] Dashboard: traffic by tool and by client key (§8) — Grafana dashboard `deploy/observability/grafana/dashboards/mcp-traffic.json` (by tool); by client from access logs, not metric labels ([runbook](runbook.md#dashboard))
- [x] Container runs as non-root with a read-only filesystem; secrets in a secret manager (§9)
- [x] CI/CD with rolling or blue-green deploys (§11) — CI publishes to GHCR; `Deploy` workflow rolls out to the Docker VM with zero dropped requests ([decision 0009](decisions/0009-docker-vm-rolling-deploy.md)); activates once the VM secrets are set
- [x] Runbook: block a client, roll back, scale out, restart (§11)
- [ ] Named owner and on-call rotation (§11)
- [x] Tool versioning policy published: add fields, never break them (§11)

**Exit:** load test passes; SLOs (p95 < 500 ms, 99.9% availability, < 1% errors) met for 2 consecutive weeks in production.

---

## Phase 3: Quality and scale

Goal: make the tools better for the model and cheaper to run.

- [~] **Model eval set:** realistic prompts → expected tool + arguments; pass rate tracked per release (§10) — 16 cases + runner; offline validation in CI; first paid run pending approval
- [-] Expand the tool catalog based on usage data and eval failures — deferred until 2 weeks of usage data ([decision 0006](decisions/0006-phase3-scope.md))
- [x] Response caching for read-only tools
- [x] Per-tool rate limits tuned from real traffic (§4) — defaults set; retune from production traffic
- [x] Detect runaway agent loops: same tool and arguments repeated in a short window (§4)
- [x] Downstream cost cap (daily spend or quota) with an alert — off by default until a paid API is connected
- [-] Progress notifications for long-running tools (§6) — not applicable: all tools finish in ms, JSON responses ([decision 0006](decisions/0006-phase3-scope.md))
- [x] Evaluate MCP resources and prompts if tools alone don't cover the use cases — added with the Redis tools ([decision 0008](decisions/0008-prompts-and-resources.md))
- [-] WAF or gateway in front if exposure widens (§9) — not needed while internal; setup guide in the runbook

- [x] Request ID correlation from client through nginx to tool logs (added during Phase 3)

**Redis tools, read-only (added 2026-11-29; built, opt-in with `MCP_REDIS_TOOLS_ENABLED`)**

Expose a developer's Redis to the model as typed tools. Read-only only in this phase; writes wait for Phase 4.

- [x] Decision record [0007](decisions/0007-redis-tools.md): typed tools rather than a generic exec tool, two modes (`readonly`, `readwrite`), no admin mode
- [x] Separate connection: `MCP_REDIS_TOOLS_URL` (default `redis://localhost:6379/0`), never the rate-limit store at `MCP_REDIS_URL`
- [x] Config: `MCP_REDIS_TOOLS_MODE=readonly` (default; `readwrite` is rejected until Phase 4), optional `MCP_REDIS_TOOLS_KEY_PREFIX`, `MCP_REDIS_TOOLS_MAX_RESULTS=100`
- [x] Typed read tools: `redis_get`, `redis_hgetall`, `redis_lrange`, `redis_xrange`, `redis_scan_keys`, plus `redis_key_info` (SCAN only; `KEYS` is never exposed)
- [x] Output caps that tell the model when results are truncated
- [x] `redis_info` tool that reports the active mode, prefix and enabled tools
- [x] Contract and abuse tests (prefix escape, wrong types, binary values, Redis down), plus a run against real Redis 7.4
- [x] Eval cases for the Redis tools: `evals/redis_cases.jsonl`, `--suite redis` (first paid run pending)
- [x] Prompts and resources ([decision 0008](decisions/0008-prompts-and-resources.md)): `catalog://categories`, `find_product`, `redis://keys/{key}`, `debug_redis_key`

Legend: `[x]` done · `[~]` partly done · `[-]` deliberately deferred or not applicable

**Exit:** eval pass rate at or above the agreed target (proposed: 90%) and monthly cost within budget.

---

## Phase 4: Trust (authentication)

Goal: add identity so the server can safely be exposed more widely and support write tools.

- [x] Auth migration plan: how clients move to OAuth without a breaking cutover — staged `MCP_AUTH_MODE` off → optional → required ([decision 0011](decisions/0011-oauth-resource-server.md))
- [x] OAuth 2.1 per the MCP authorization spec (protected resource metadata, token validation) — resource server: JWKS-validated JWTs, RFC 9728 metadata, RFC 8707 audience
- [x] Scopes per tool; rate limits keyed on user instead of IP — `catalog:read`, `redis:read`, `redis:write`; limits key on `sub`
- [x] Audit log of who called what — `mcp_server.audit`, one line per tool call, resource read and prompt
- [x] Write tools only after auth exists: confirmation, idempotency keys, dry-run mode, allow-lists (§5) — two-step signed confirmation (doubles as idempotency key), key allow-list ([decision 0012](decisions/0012-guarded-redis-writes.md))
- [x] Redis `readwrite` mode: `set`, `hset`, `del` (single key), all confined to the key prefix and to a scope per tool — `redis_set`, `redis_hset`, `redis_del`, scope `redis:write`
- [ ] Revisit exposure: wider internal access or public, with the threat model updated
- [ ] Client-aware behaviour: per-client profiles (tools shown, deadlines, output caps, verbosity, rate limits), chosen from the token's client ID; untrusted client names change presentation only ([client profiles spec](specs/client-profiles.md), voice R13; target 0.12.0)

**Exit:** auth enforced for all clients; no-auth path retired.

---

## Risks to the roadmap

| Risk | Impact | Mitigation |
|---|---|---|
| Phase 0 questions stay open | Phases 1–2 build the wrong guardrails | Time-box Phase 0; default to internal-only + read-only |
| Shared NAT IPs break per-IP limits | Legitimate users get throttled | Client ID header as a secondary key; tune from Phase 1 logs |
| Write tools requested before auth | Anyone on the network can change data | Hard rule: no write tools before Phase 4 |
| Tool schema changes break clients | Agents fail silently | Contract tests (Phase 1) + versioning policy (Phase 2) |
| Redis tools pointed at the rate-limit store | The model reads or changes limiter keys | Separate `MCP_REDIS_TOOLS_URL`; refuse to start if it matches `MCP_REDIS_URL` |
| Read-only Redis tools feel too limited | Developers ask for writes before auth exists | Hold the Phase 4 rule; check eval cases to confirm read-only covers debugging tasks |
| Downstream cost from abuse | Unexpected spend | Rate limits now; cost cap in Phase 3 (move earlier if tools call paid APIs) |

---

## Docs to add along the way

| Doc | Phase |
|---|---|
| `docs/tool-catalog.md` | 0 |
| `docs/threat-model.md` | 0 |
| `docs/decisions/` (decision records) | 0 |
| `docs/data-handling.md` | 0 |
| `docs/runbook.md` | 2 |
| `evals/` (eval prompts and expected calls) | 3 |
| `docs/auth-migration.md` | 4 |
