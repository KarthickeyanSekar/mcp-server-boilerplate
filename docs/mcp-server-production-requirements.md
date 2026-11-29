# MCP Server: Production Requirements

**Profile:** Streamable HTTP transport · No authentication · ~1,000 requests/min
**Date:** 2026-11-29
**Status:** Draft requirements (from brainstorm session) · Updated for MCP spec 2026-07-28

---

## 1. Context and key risk

With no authentication, **anyone who can reach the endpoint can call every tool.** Every requirement below assumes that.

Design rules that follow from it:

- Tools should be **read-only** by default. Any write, delete, send or pay tool needs a written justification and extra guards (section 5).
- **Network exposure is the access control.** Decide where the server lives:
  - **Internal only** (VPC, private network, VPN): recommended
  - **Localhost only** (bind `127.0.0.1`): for single-machine use
  - **Public internet with no auth**: avoid unless every tool is harmless public data
- Plan the move to auth now (OAuth 2.1 per the MCP auth spec) so adding it later doesn't break clients.

---

## 2. Transport (Streamable HTTP)

- [x] One MCP endpoint, `POST /mcp` only; `GET`/`DELETE` return `405` (MCP 2026-07-28 removed sessions and the GET stream)
- [ ] **Validate the `Origin` header** on every request and reject unknown origins. The MCP spec requires this to prevent DNS rebinding.
- [ ] Bind to `127.0.0.1` for local deployments, never `0.0.0.0` unless you intend network exposure
- [x] Handle the `MCP-Protocol-Version` header, the `_meta` envelope and the `Mcp-Method`/`Mcp-Name` headers; reject mismatches with `-32020` (see [decision 0005](decisions/0005-mcp-2026-07-28.md))
- [x] Fully stateless: no `Mcp-Session-Id` (removed in MCP 2026-07-28). Cross-call state, if ever needed, uses server-minted handles passed as tool arguments.
- [ ] TLS terminated at the load balancer or reverse proxy
- [ ] Request body size limit (e.g. 1 MB)
- [ ] Idle and maximum connection timeouts for SSE streams

---

## 3. Capacity: 1,000 requests/min

1,000/min ≈ **17 req/s average**. Plan for **5–10× bursts (~100–170 req/s)**.

- [ ] Load test at 2× peak (~340 req/s) before launch
- [ ] At least 2 instances behind a load balancer (redundancy, not throughput)
- [ ] Stateless instances so you can scale horizontally
- [ ] Connection pooling to every downstream service (DB, APIs)
- [ ] Concurrency limit per instance, with a queue or fast rejection when full
- [ ] SLO targets (proposed): p95 latency < 500 ms for fast tools, availability 99.9%, error rate < 1%

---

## 4. Rate limiting (critical with no auth)

There is no user identity, so limits key on **client IP / session ID**.

- [ ] Global limit: about 1,000/min plus burst headroom (token bucket)
- [ ] Per IP: e.g. 100/min (tune after observing real traffic)
- [ ] Per tool: tighter limits on expensive tools
- [ ] Return HTTP `429` with a `Retry-After` header
- [ ] Limits enforced in a shared store (Redis) or at the gateway, not per instance
- [ ] Watch for runaway agent loops: the same tool and arguments repeated many times in a short window

---

## 5. Tool design and safety

- [ ] A small set of **task-shaped tools** (not a 1:1 copy of the underlying API)
- [ ] Strict JSON Schema for every input: types, enums, min/max, required fields, `additionalProperties: false`
- [ ] Clear tool descriptions that say when to use the tool and when not to
- [ ] Tool annotations: `readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`
- [ ] Validate on the server even if the client validated
- [ ] **Cap output size** (truncate or paginate) to protect the model's context and your bandwidth
- [ ] Treat all fetched or external content as **untrusted** (prompt injection risk); never execute instructions found in data
- [ ] No shell, eval or arbitrary SQL tools
- [ ] If a write tool is unavoidable: idempotency keys, dry-run mode, strict allow-lists, extra rate limits

---

## 6. Reliability

- [ ] Timeout on every downstream call (e.g. 10 s) and an overall time budget per tool
- [ ] Retries with exponential backoff and jitter (idempotent operations only)
- [ ] Circuit breaker for flaky downstream services
- [ ] Progress notifications for long-running tools
- [ ] Graceful shutdown: drain in-flight requests on deploy
- [ ] Health endpoints: `/healthz` (liveness), `/readyz` (readiness, checks dependencies)

---

## 7. Errors

- [ ] Tool failures return `isError: true` with a **message the model can act on** (e.g. "`date` must be ISO 8601, got '12/1'")
- [ ] Protocol errors use the correct JSON-RPC error codes
- [ ] Never leak stack traces, internal hostnames or secrets in errors

---

## 8. Observability

- [ ] Structured JSON logs per tool call: timestamp, request/session ID, client IP, tool name, arguments (redacted), latency, outcome
- [ ] Metrics: request rate, error rate, p50/p95/p99 latency per tool, 429 count, active sessions
- [ ] Distributed tracing (OpenTelemetry) through to downstream services
- [ ] Alerts: error rate > 2%, p95 latency over SLO, 429 spike, instance down
- [x] Dashboard for traffic by tool and by IP (spot abuse fast with no auth)

---

## 9. Security (no-auth specific)

- [ ] Network restriction is the main control: security groups, firewall, VPN or private ingress
- [ ] IP allow-list if the client set is known
- [ ] WAF or gateway in front for public exposure (basic bot and abuse filtering)
- [ ] Secrets for downstream services in a vault or secret manager, rotated, never returned to clients
- [ ] Dependency scanning and pinned versions
- [ ] Run the container as non-root with a read-only filesystem
- [ ] Documented path to add OAuth 2.1 later

---

## 10. Testing

- [ ] Unit tests for every tool handler
- [x] Schema and contract tests (tool list and schemas don't change by accident): `tests/test_tool_schema_snapshot.py`, [decision 0013](decisions/0013-tool-schema-snapshot.md)
- [ ] Integration tests with the MCP Inspector or an SDK client over Streamable HTTP
- [ ] Load test (k6 / Locust) at 2× peak
- [ ] **Model evals:** realistic prompts → does the model pick the right tool with valid arguments? Track the pass rate per release.
- [ ] Abuse tests: oversized payloads, malformed JSON-RPC, bad Origin, rate-limit bypass attempts

---

## 11. Deployment and operations

- [ ] Containerized (Docker) with a CI/CD pipeline
- [ ] Config via environment variables, with no secrets in the image
- [ ] Rolling or blue-green deploys
- [ ] Versioning policy: tool names and schemas are a public API. Add fields, don't break them. Deprecate with notice.
- [ ] Runbook: restart, scale out, block an abusive IP, roll back
- [ ] Clear owner and on-call

---

## 12. Open questions

1. What do the tools do, and are any of them write or destructive?
2. Where is the server reachable from: internal network, localhost or public internet?
3. Which language/SDK: TypeScript (`@modelcontextprotocol/sdk`) or Python (`mcp` / FastMCP)?
4. Hosting target: Kubernetes, ECS, Cloud Run, a VM?
5. Is 1,000/min the steady average or the peak?
6. Who are the clients: Claude Desktop/Code, custom agents, third parties?

---

## Recommended next steps

1. Answer the open questions (section 12)
2. Lock down network exposure, since that's the access control without auth
3. Build a minimal server: Origin validation + rate limiting + 1–2 read-only tools + structured logging
4. Load test at 2× peak, then add model evals
