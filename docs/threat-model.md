# Threat Model

**Scope:** Internal-only, unauthenticated, read-only MCP server ([decision 0001](decisions/0001-exposure-and-auth.md))

For the full system description (components, trust boundaries, data flows) see the [Software Design Document](software-design-document.md); for tool input see [threat-modeling/](threat-modeling/README.md).

| # | Threat | Likelihood | Impact | Controls | Status |
|---|---|---|---|---|---|
| T1 | Anyone on the network calls any tool | High | Low (read-only data) | Internal network only; read-only tools; IP allow-list optional | Phase 1 ✅ |
| T2 | DNS rebinding from a browser page | Medium | Medium | Host and Origin validation (SDK transport security), required by MCP 2026-07-28 | Phase 1 ✅ |
| T3 | Runaway agent loop or flood | High | Medium (availability, cost) | Global and per-client token buckets, `429` + `Retry-After` | ✅ Shared across instances via Redis (0.2.0) |
| T4 | Oversized or malformed payloads | Medium | Low | 1 MB body cap, JSON-RPC validation, strict schemas | Phase 1 ✅ |
| T5 | Prompt injection via returned data | Medium | Medium | Return structured data only; never follow instructions found in data; output caps | Partial: depends on the data source |
| T6 | Leaking internals in errors | Low | Medium | Generic `ToolError` messages; stack traces only in server logs | Phase 1 ✅ |
| T7 | Sensitive data in logs | Medium | Medium | Key-based redaction, value truncation ([data-handling.md](data-handling.md)) | Phase 1 ✅ |
| T8 | Client-ID spoofing to dodge limits | Medium | Low | Client ID is combined with the IP, never used alone; global limit as backstop. With auth: limits key on the token's `sub` | ✅ Fixed by auth (`MCP_AUTH_MODE`, decision 0011); residual while anonymous callers are allowed |
| T9 | Downstream cost abuse | Low (no paid APIs yet) | High if paid APIs are added | Rate limits, response cache, daily downstream quota (`MCP_DOWNSTREAM_DAILY_QUOTA`) with alerts at 80% and 100% | ✅ Control ready (0.4.0); turn on when a paid API is connected |
| T11 | Agent stuck in a loop repeating one call | High | Medium (load, cost) | Loop detection by argument fingerprint, `429` with a stop message, alert | ✅ 0.4.0 |
| T12 | Log or header injection via a caller-supplied request ID | Low | Low | IDs accepted only if they match `^[A-Za-z0-9._:-]{8,128}$`, otherwise replaced | ✅ 0.4.0 |
| T10 | Compromised dependency or build input | Low | High (with Redis tools: access to developer data) | Exact versions with hashes in `requirements.lock.txt` / `requirements-dev.lock.txt`, installed with `--require-hashes` in CI and the image; CI fails if the lock is stale; base image pinned by digest; Actions pinned by commit SHA; Dependabot updates as reviewed PRs; `pip-audit` for known CVEs | ✅ 0.5.0. Residual: a malicious release accepted in a Dependabot PR; review changelogs before merging |
| T13 | Redis tools expose a developer's Redis to anyone on the network (no auth yet) | Medium | High (cache, session or queue data) | Opt-in (`MCP_REDIS_TOOLS_ENABLED`, off by default); read-only; key prefix; result caps; refuses the rate-limit store | Accepted while internal-only. Enable only where everyone on the network may read that Redis. |
| T14 | Prompt injection through Redis values | Medium | Medium | Values returned as structured data; `debug_redis_key` tells the model to treat values as data; read-only tools limit what an injected instruction can do | Partial |
| T15 | Prompt injection or abuse through the voice tool's free-text `utterance` (on by default) | Medium | Low (read-only catalog) | 300-char cap, strict schema, 60/min per-tool limit, loop detection; output is catalog data plus a server-built `speak` sentence; arguments redacted and truncated in logs | ✅ Controls in place. Turn off with `MCP_VOICE_TOOLS_ENABLED=false` if not needed |
| T16 | Traffic sniffed or altered inside the network (nginx → server, server → Redis) | Low | Medium (Redis tools data, rate-limit counters) | Container network only; `rediss://` supported for both Redis URLs | Accepted while internal-only. Use `rediss://` for the Redis tools target when it holds sensitive data |
| T17 | Grafana dashboards readable without login | Low | Low (metrics only) | Login required: anonymous access and sign-up off; admin password from a git-ignored `.env`, and compose refuses to start without it; ports bound to `127.0.0.1` | ✅ Unreleased. Residual: one shared admin account; add per-person accounts or SSO before wider use |
| T18 | Forged, stolen or replayed access tokens | Medium | High once auth gates Redis and writes | Signature against the issuer's JWKS, asymmetric algorithms only, exact issuer, audience bound to this server (RFC 8707), `exp` required, https-only JWKS, tokens never logged; unknown `kid` refreshes keys at most once a minute | ✅ Unreleased (decision 0011). Residual: a stolen unexpired token works until `exp`; keep token lifetimes short at the IdP |
| T20 | Model overwrites or deletes data (misread prompt, prompt injection) | Medium | High | Writes need auth + `redis:write`; key allow-list under the prefix; one key per call; dry run first, apply only with a signed confirmation bound to the exact change, caller and previewed value (5 min); type never replaced; value cap; per-tool limits; audit log | ✅ Unreleased (decision 0012). Residual: clients that auto-approve tools can apply without a human; keep the allow-list narrow |
| T19 | Anonymous access lingering after auth ships | Medium | Medium | Staged `MCP_AUTH_MODE` (optional → required); audit log names anonymous callers; anonymous never gets `redis:write` | Open until mode is `required` (Phase 4 exit) |

**Review this doc** whenever exposure changes, a tool is added, or auth lands. Update the [SDD](software-design-document.md) and [threat-modeling/tm.py](threat-modeling/tm.py) in the same change.
