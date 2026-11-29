# 0012: Guarded Redis writes: two-step confirmation, allow-list, auth required

**Status:** Accepted · 2026-11-29 · Implements the `readwrite` mode planned in [decision 0007](0007-redis-tools.md); needs [decision 0011](0011-oauth-resource-server.md)

## Context
Phase 4 allows write tools once identity exists, with confirmation, idempotency, a dry-run mode and allow-lists (requirements §5). A model calling a write tool is the riskiest thing this server can do: a misread prompt or a prompt injection in returned data (T14) could overwrite or delete real data.

## Decision
- **Three tools, one key each:** `redis_set` (string, optional TTL), `redis_hset` (one hash field), `redis_del` (one key). No patterns, no multi-key, no `FLUSH*`, no scripts. Registered only with `MCP_REDIS_TOOLS_MODE=readwrite`.
- **Auth is mandatory:** readwrite refuses to start with `MCP_AUTH_MODE=off`; the tools need the `redis:write` scope, which anonymous callers can never hold. The caller's verified `sub` reaches the tools through an internal header that the guard strips from client requests.
- **Allow-list:** `MCP_REDIS_TOOLS_WRITE_PATTERNS` (globs, each under the key prefix) is required; keys outside it are refused even inside the prefix. Values are capped (`MCP_REDIS_TOOLS_MAX_WRITE_BYTES`, default 64 KB); TTL 1 s – 30 days. `redis_set` never replaces a key of another type.
- **Dry run + confirmation:** a call without `confirmation` writes nothing; it returns the current value, the new value and a confirmation. The confirmation is an HMAC (`MCP_REDIS_TOOLS_CONFIRM_SECRET`, same on every instance) over the operation, key, arguments, caller and a fingerprint of the value previewed, valid 5 minutes. Applying needs the same arguments and caller, and the key must still hold the previewed value; otherwise the model must preview again (no lost updates). Tool descriptions tell the model to show the preview and apply only after the user agrees.
- **Idempotency:** `SET`, `HSET` and `DEL` to a fixed value are idempotent, and the confirmation acts as the idempotency key: repeating an applied write returns `applied: true, note: "Already applied."` without writing. So nginx's POST retries (decision 0009) and client retries are safe, and `non_idempotent` can stay.
- **Audit:** every applied write logs `redis_write` to `mcp_server.audit` with subject, tool, key and operation (no values). Tool-call logs record the key and whether it was confirmed, never the value.
- **Rate limits:** `redis_set` and `redis_hset` 20/min, `redis_del` 10/min per caller by default.

## Alternatives considered
- **MCP elicitation** (server asks the user to confirm): the best UX where supported, but stateless JSON transport (decision 0002) has no server-to-client requests. The two-step flow works with every client; elicitation can be added later.
- **Server-side pending-write store:** needs shared state across instances; the signed confirmation is stateless.
- **Generic `redis_exec`:** rejected in decision 0007 and still rejected.

## Consequences
- The confirmation proves the change was previewed in this conversation, not that a human approved it: a client that auto-approves tools can still apply writes. Keep the allow-list narrow and the scope rare.
- Rotating `MCP_REDIS_TOOLS_CONFIRM_SECRET` invalidates pending confirmations (at most 5 minutes' worth).
- A deleted key cannot be restored: `redis_del` previews the type (and value for strings) only.
