# 0014: One HTTP client for every downstream, and deferred tool calls

**Status:** Accepted · 2026-11-29 · Builds on [decision 0013](0013-voice-short-lived-state.md); implements [voice spec](../specs/voice-ready-server.md) 0.10.0

## Context
A boilerplate server will be connected to APIs we can't predict, and any of them can be slow, flaky, rate-limited, token-protected or paid. Solving that per integration means each one gets it slightly wrong. 0.9.0 gave `find_products` background jobs; other tools need the same.

## Decision
- **`DownstreamHttpClient`** (`infrastructure/http_downstream.py`) is the one way adapters call HTTP APIs. It provides:
  - timeouts, plus retries with jittered backoff on timeouts, 429 and 5xx, for idempotent requests only;
  - a circuit breaker;
  - OAuth2 client-credentials tokens, refreshed early and retried once on 401;
  - an optional daily quota;
  - metrics per downstream.
  Errors map to `DownstreamUnavailable` (retryable), `DownstreamRejected` (fix the input) and `DownstreamQuotaExceeded`; 404 returns `None`. Bodies, tokens and secrets are never logged.
- **`HttpProductRepository`** is the worked example adapter, enabled by `MCP_CATALOG_API_URL`. It replaces the in-memory sample catalog. It isn't wrapped in `ResilientProductRepository`, because the client already handles retries, and nesting them would multiply attempts.
- **Deferred tools.** `DeferredJobs` (`interface/job_tools.py`) lets any tool run its work against a deadline (`MCP_TOOL_DEADLINES`, default `MCP_VOICE_DEADLINE_S`) and return a `job_id` when it's slow. `get_job_result` reads any job the caller owns, through a decoder per tool, and `cancel_find` stops any job. Existing chat tools are unchanged: deferral is opt-in per tool.
- **Dependency:** `httpx2` is declared directly. It was already installed through the MCP SDK.

## Consequences
- New integrations follow [slow-downstreams.md](../slow-downstreams.md) instead of writing HTTP code by hand.
- Limits, documented in the guide's scalability section:
  - jobs run in-process, so a restart loses running work;
  - `DailyQuota` is counted per replica;
  - a cancel only stops the downstream call on the replica that started it.
  A queue and workers are the next step when those matter.
- New threat T22: a downstream secret leaks, or a paid quota is drained.
