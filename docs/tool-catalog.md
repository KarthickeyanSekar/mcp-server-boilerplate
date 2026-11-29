# Tool Catalog

Tool names and schemas are a public API. Add optional fields; never rename or remove without a deprecation notice. `tests/test_interface.py::test_tools_list_contract` and `tests/test_tool_schema_snapshot.py` ([decision 0015](decisions/0015-tool-schema-snapshot.md)) fail on any accidental change.

> **Note:** v1 ships with a sample product catalog (`InMemoryProductRepository` in `src/mcp_server/infrastructure/product_repository.py`). Replace it with a real repository (see [architecture.md](architecture.md#how-to-extend)) and update this table.

| Tool | Purpose | Read/write | Inputs | Latency budget | Rate limit |
|---|---|---|---|---|---|
| `search_products` | Find products by name when the SKU is unknown | Read-only | `query` (1–100 chars), `category` (enum, optional), `in_stock_only` (bool), `page` (1–1000), `page_size` (1–50) | p95 < 300 ms | 60/min per client (plus the shared 100/min client limit) |
| `get_product` | Full details for one known SKU | Read-only | `sku` (pattern `SKU-\d{4}`) | p95 < 200 ms | 120/min per client (plus the shared 100/min client limit) |
| `find_products` | Voice-first finder: takes the user's words as spoken, returns a read-aloud `speak` sentence and at most 3 items, or a clarifying question with `options` when the request is too vague (on by default; `MCP_VOICE_TOOLS_ENABLED`) | Read-only | `utterance` (1–300 chars), `max_price` (> 0, optional), `in_stock_only` (bool, optional), `category` (enum, optional) | p95 < 300 ms | 60/min per client (plus the shared 100/min client limit) |
| `get_find_result` | Check a slow `find_products` search by `job_id` (voice tools; [decision 0013](decisions/0013-voice-short-lived-state.md)) | Read-only | `job_id` (pattern `job_` + 16 chars) | p95 < 100 ms | 120/min per client (plus the shared 100/min client limit) |
| `cancel_find` | Stop the caller's own slow job (any deferrable tool, e.g. `find_products`) | Changes the caller's own job only (`readOnlyHint: false`, not destructive) | `job_id` | p95 < 100 ms | 30/min per client (plus the shared 100/min client limit) |
| `get_job_result` | Read any slow tool call that returned a `job_id` ([decision 0014](decisions/0014-downstream-http-and-deferred-tools.md)) | Read-only | `job_id` (pattern `job_` + 16 chars) | p95 < 100 ms | 120/min per client (plus the shared 100/min client limit) |
| `describe_match` | Details for item 1–3 of a voice result, without searching again | Read-only | `result_id` (pattern `res_` + 16 chars), `choice` (1–3) | p95 < 200 ms | 60/min per client (plus the shared 100/min client limit) |

### Redis tools (opt-in: `MCP_REDIS_TOOLS_ENABLED=true`; [decision 0007](decisions/0007-redis-tools.md))
All read-only. Every `key` and `pattern` must start with `MCP_REDIS_TOOLS_KEY_PREFIX`. Counts are capped at `MCP_REDIS_TOOLS_MAX_RESULTS` (100). No result cache: reads are live.

| Tool | Purpose | Inputs | Output |
|---|---|---|---|
| `redis_info` | Mode, prefix, cap, connectivity, tool list | none | `mode`, `key_prefix`, `max_results`, `connected`, `server_version`, `tools` |
| `redis_scan_keys` | Find keys by glob, a page at a time (`SCAN`) | `pattern` (optional), `cursor` (≥ 0) | `keys`, `next_cursor` (0 = done), `truncated` |
| `redis_key_info` | Type, TTL and size without reading the value | `key` | `type`, `ttl_s` (null = no expiry), `size` |
| `redis_get` | String value and TTL | `key` | `value`, `binary`, `truncated`, `length`, `ttl_s` |
| `redis_hgetall` | Hash fields (via `HSCAN`) | `key` | `fields`, `total_fields`, `truncated` |
| `redis_lrange` | Range of list items | `key`, `start` (≥ 0), `count` (1–1000) | `items`, `start`, `length`, `truncated` |
| `redis_xrange` | Stream entries in ID order | `key`, `start` (`-`, ID or `next_start`), `end` (`+` or ID), `count` (1–1000) | `entries`, `length`, `next_start` |
| `redis_set` ✎ | Set a string key, optional TTL. Two-step | `key`, `value`, `ttl_s` (1–2592000, optional), `confirmation` | `applied`, `before`, `after`, `confirmation`, `expires_in_s`, `note` |
| `redis_hset` ✎ | Set one hash field. Two-step | `key`, `field`, `value`, `confirmation` | same as `redis_set` |
| `redis_del` ✎ | Delete one key. Two-step | `key`, `confirmation` | same as `redis_set` |

✎ Write tools: only with `MCP_REDIS_TOOLS_MODE=readwrite` and auth, need scope `redis:write`, keys must match `MCP_REDIS_TOOLS_WRITE_PATTERNS`. The first call is a dry run that returns a confirmation; the second, with the same arguments and that confirmation, applies it ([decision 0012](decisions/0012-guarded-redis-writes.md)). Limits: 20/min (`redis_set`, `redis_hset`), 10/min (`redis_del`).

Errors tell the model what to do next: a missing key points to `redis_scan_keys`, a wrong type names the right tool, a key outside the prefix names the prefix, and an unreachable Redis says to retry.

### Prompts and resources ([decision 0008](decisions/0008-prompts-and-resources.md))
| Name | Kind | When registered |
|---|---|---|
| `catalog://categories` | Resource | Always |
| `find_product(need)` | Prompt | Always |
| `redis://keys/{key}` | Resource template | With the Redis tools |
| `debug_redis_key(key, symptom?)` | Prompt | With the Redis tools |

## Outputs (`outputSchema` / `structuredContent`)
| Tool | Output model |
|---|---|
| `search_products` | `SearchResultOut`: `items[]` (`ProductOut`), `page`, `total`, `has_more`, `truncated`, `note` |
| `get_product` | `ProductOut`: `sku`, `name`, `category`, `price`, `in_stock` |
| `find_products` | `FindProductsOut`: `speak`, `items[]` (`SpokenItemOut`: `sku`, `name`, `price`, `price_spoken`, `in_stock`), `more_available`, `understood`, `needs_clarification`, `options[]` (up to 4 categories; `items` is empty when clarifying), `timed_out` (no answer yet), `job_id` (search still running: call `get_find_result`), `result_id` (pass to `describe_match`) |
| `get_find_result` | `FindProductsOut` (same as `find_products`) |
| `cancel_find` | `CancelFindOut`: `cancelled`, `speak` |
| `get_job_result` | `JobResultOut`: `status` (`pending`, `done`, `failed`, `cancelled`), `tool`, `message`, `result` (the tool's own output once done) |
| `describe_match` | `DescribeMatchOut`: `speak`, `item` (`ProductOut`) |

## Rules for every tool
- Typed return model, so the tool publishes an `outputSchema` (MCP 2026-07-28)
- Annotations: `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`
- The description says when to use the tool and when to use a different one instead
- Output is capped at `MCP_MAX_OUTPUT_CHARS` (20,000). Lists are paginated and set `truncated: true` when cut.
- Results are cached for `MCP_CACHE_TTL_S` (30 s)
- More than 10 identical calls (same client, tool and arguments) per minute are rejected as a runaway loop
- Every case in `evals/cases.jsonl` must stay valid; `tests/test_evals_dataset.py` checks this
- Errors return `isError: true` with a message that tells the model what to do next

## Adding a tool
1. Add a row here, including its read/write status and latency budget
2. Add the use case in `application/` and the adapter in `src/mcp_server/interface/mcp_tools.py`, with strict input and output models
3. Update the contract test, add unit tests, and add eval cases to `evals/cases.jsonl` (including at least one case where the tool should *not* be chosen)
4. Set its per-tool limit in `MCP_TOOL_RATE_LIMITS`
5. Run the paid eval and record the result in the runbook
6. Write tools are not allowed before Phase 4 ([decision 0001](decisions/0001-exposure-and-auth.md))
