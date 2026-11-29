# 0007: Redis tools: typed, read-only until auth, separate from the rate-limit store

**Status:** Accepted · 2026-11-29 · Target: Phase 3 (read-only), Phase 4 (read-write)

## Context
Developers want the model to inspect their Redis while debugging (stale cache keys, queue contents, stream entries). That means exposing Redis to the model as tools, which is a new use case rather than tuning the existing catalog.

[Decision 0006](0006-phase3-scope.md) deferred expanding the tool set until there are 2 weeks of usage data. This decision is an explicit exception: that deferral was about learning which catalog tools to add, and usage data on the catalog tools says nothing about Redis debugging.

## Decisions

| Item | Choice | Why |
|---|---|---|
| Tool shape | Typed tools (`get`, `hgetall`, `lrange`, `xrange`, `scan_keys`, `redis_info`), not a generic `redis_execute(command, args)` | The model picks the right tool more reliably from clear schemas. Permissions become "which tools exist" instead of parsing raw commands. |
| Modes | `readonly` (default) and `readwrite`. No `admin` mode. | Destructive commands (`FLUSHDB`, `CONFIG SET`, pattern deletes) belong in `redis-cli`, not in a model's hands. |
| Write timing | `readwrite` was rejected at startup until Phase 4 (auth). Now available with auth: see [decision 0012](0012-guarded-redis-writes.md) | Keeps the rule: no write tools before auth. |
| Connection | New `MCP_REDIS_TOOLS_URL`, default `redis://localhost:6379/0` | One URL covers host, port, database, password and TLS (`rediss://`). No separate host or port settings. |
| Isolation | The server refuses to start if `MCP_REDIS_TOOLS_URL` matches `MCP_REDIS_URL` | `MCP_REDIS_URL` holds the rate limits. If both pointed at the same Redis, the model could read or change limiter keys. |
| Key scope | Optional `MCP_REDIS_TOOLS_KEY_PREFIX`; every key and scan pattern is confined to it | Stops the tools from touching other apps on a shared Redis. |
| Output size | `MCP_REDIS_TOOLS_MAX_RESULTS=100`; truncated results say so | A large hash or list would otherwise fill the model's context. |
| Key listing | `SCAN` only; `KEYS` is never exposed | `KEYS` blocks Redis on large databases. |
| Self-description | `redis_info` reports the mode, prefix, caps and enabled tools | The model can explain its limits ("read-only; set `MCP_REDIS_TOOLS_MODE=readwrite`") instead of failing without a reason. |

### Phase 4 scope (read-write)
`set`, `hset` and single-key `del`, confined to the key prefix, with a scope per tool once OAuth exists.

### Not built
| Capability | Revisit when |
|---|---|
| Fine-grained allowlist (`MCP_REDIS_TOOLS_ENABLED`) | Developers ask to turn off individual tools within a mode |
| Several Redis targets | A developer needs more than one Redis in a single session |
| Dry-run for writes | Phase 4, together with the other write-tool safeguards |

## Consequences
- The tools need new contract tests, abuse tests (oversized values, prefix escape) and eval cases before release.
- Read-only is a bet: if the eval cases show debugging tasks need writes, the pressure to bring Phase 4 forward grows. The rule holds anyway.
- Pointing the tools at a production Redis is allowed. Read-only mode and output caps are the protection, so the runbook should say so.

## Amendment (2026-11-29, during build)
- **Opt-in:** the tools are registered only when `MCP_REDIS_TOOLS_ENABLED=true` (default `false`). The server has no auth yet, so on by default would expose a Redis to everyone on the network ([threat T13](../threat-model.md)). When enabled, the URL still defaults to `redis://localhost:6379/0`, and the "not the rate-limit store" check applies.
- **Tool names** are prefixed `redis_` to avoid clashes: `redis_info`, `redis_scan_keys`, `redis_key_info`, `redis_get`, `redis_hgetall`, `redis_lrange`, `redis_xrange`.
- **Added `redis_key_info`** (type, TTL, size without reading the value): the cheapest way to check a stale cache entry, and it tells the model which read tool fits the type.
- **Prefix rule:** keys and patterns must start with the prefix, otherwise the call is refused. The prefix can't contain glob characters, so a pattern can never match outside it; scan results are filtered again as a backstop.
- **Bounds:** `HGETALL` is implemented with `HSCAN`; each call makes at most 10 `SCAN`/`HSCAN` calls; collection elements are cut at 1,000 characters and single strings at `MCP_MAX_OUTPUT_CHARS`.
- **`redis_info` checks connectivity with `PING`;** the server version is optional because some managed services and ACLs block `INFO`.
- Prompts and resources for Redis: see [decision 0008](0008-prompts-and-resources.md).

