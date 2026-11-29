# 0006: Phase 3 scope: caching, abuse controls, evals; no resources, prompts or progress yet

**Status:** Accepted · 2026-11-29 · Release 0.4.0

## Decisions

### Built
| Item | Choice | Why |
|---|---|---|
| Response cache | In-process TTL + LRU decorator (`CachingProductRepository`), 30 s, 1,000 entries | Read-only data that changes slowly. Per-instance is enough: a miss costs one downstream call. Not-found results are cached too, so repeated bad SKUs don't hit the downstream. |
| Downstream cost cap | `BudgetedProductRepository` with a per-UTC-day counter; off by default | No paid API yet. The control exists so it can be turned on by config the day one is connected. In-process for now; move the counter to Redis `INCR` if the downstream is billed per call across instances. |
| Per-tool limits | Token bucket per client per tool (`MCP_TOOL_RATE_LIMITS`) | Expensive tools can get a tighter limit than cheap ones. |
| Runaway loop detection | Same client + tool + argument fingerprint above N/min → `429` with a message telling the agent to stop | Catches the most common agent failure without blocking legitimate varied traffic. |
| Request correlation | Reuse a safe caller `X-Request-Id` or mint one at nginx/app; stamped on every log record and trace span | One ID follows a call from client to nginx to tool logs. |
| Model evals | 16 cases, deterministic grader, `claude-opus-5-5`, 90% pass threshold; offline validation runs in every test run | Tool descriptions are prompts. Changing them changes model behaviour, so they need a regression check. |

Ordering of repository decorators: **Caching → Budgeted → Resilient → real repository**. Cache hits never spend quota, and retries count as one budgeted call.

### Evaluated and not built
| Capability | Decision | Revisit when |
|---|---|---|
| **MCP resources** | Not now. The catalog is queried, not browsed, so tools fit better. | Clients need to attach a whole document (e.g. a price list) as context |
| **MCP prompts** | Not now. No repeated multi-step workflow to package yet. | Eval failures show users needing a guided flow (e.g. "compare products") |
| **Progress notifications** | Not applicable. Every tool finishes in milliseconds, and the server uses JSON responses (no SSE stream to carry progress). | A tool's p95 goes above about 2 s |
| **Expanding the tool set** | Deferred until there's real usage data (`mcp_tool_calls_total`) and real eval failures to learn from | After 2 weeks of production traffic |
| **WAF / gateway** | Not needed while internal-only. Setup guidance is in the [runbook](../runbook.md#if-exposure-widens-waf-or-gateway). | Exposure widens beyond the private network |

## Consequences
- Evals cost money per run (16 calls per run), so they are run per release, not per commit. CI runs only the offline validation.
- The cache means data can be up to 30 s stale. Set `MCP_CACHE_TTL_S=0` for a data source that needs live reads.
