# Slow and third-party downstreams

Any tool can be slow: a catalog API, a CRM, a booking engine, a search service. This guide covers the general problem and the building blocks this boilerplate provides ([decision 0014](decisions/0014-downstream-http-and-deferred-tools.md), [decision 0013](decisions/0013-voice-short-lived-state.md)).

## The problem

| Symptom | Why it hurts | Worst for |
|---|---|---|
| A call takes 5–10 s | Voice callers hear silence and hang up; chat agents stall | Voice |
| The API fails now and then (timeouts, 5xx, 429) | One bad response becomes a user-visible error | All |
| The API goes down | Every call waits for its timeout, piling up load | All |
| It needs OAuth tokens | Tokens expire mid-conversation | All |
| Every call costs money or quota | A runaway agent loop drains the budget | Paid APIs |
| It returns big or odd payloads | Model context fills up; a bad field crashes the tool | All |
| Its errors carry internal detail | Details leak to the model and the user | All |

## The solutions

| Problem | Building block | Where |
|---|---|---|
| Flaky calls | Per-call timeout, retries with jittered backoff on timeouts, 429 and 5xx (idempotent requests only) | `DownstreamHttpClient` |
| API down | Circuit breaker: fail fast instead of waiting | `DownstreamHttpClient` |
| OAuth tokens | Client-credentials token, cached, refreshed early, retried once on 401 | `ClientCredentials` |
| Paid quota | Daily call cap per downstream; a per-tool rate limit | `DailyQuota`, `MCP_TOOL_RATE_LIMITS` |
| Odd payloads | Map into domain models in the adapter; cap item counts; reject bad shapes as `DownstreamUnavailable` | Your adapter (see `HttpProductRepository`) |
| Leaky errors | 4xx → `DownstreamRejected` ("check the arguments"), outages → `DownstreamUnavailable`; bodies never logged or echoed | `DownstreamHttpClient`, `run_tool` |
| Slow calls | Deadline per tool; past it the tool returns a `job_id` and keeps working; `get_job_result` reads it, `cancel_find` stops it | `DeferredJobs`, `MCP_TOOL_DEADLINES` |
| Silence on voice | A spoken "still working" message with the `job_id`; partial results (what's known so far) in the first reply | Your tool's output |
| Seeing it | `mcp_downstream_http_total`, `mcp_downstream_http_seconds`, `mcp_background_jobs_total`, traces per call | `observability.py` |

## Recipe: connect a new API

1. **Port** in `domain/ports.py` that describes what the application needs (e.g. `OrderLookup.get(order_id)`), not the vendor's API.
2. **Adapter** in `infrastructure/` that implements the port on top of `DownstreamHttpClient`. Map responses into frozen domain dataclasses, cap list sizes, and raise `DownstreamUnavailable` on unexpected shapes. `HttpProductRepository` is the worked example.
3. **Settings** in `config.py` (URL, token URL, client ID, secret with `repr=False`, daily quota), `.env.example` and the README table. Require https.
4. **Wire** it in `bootstrap.py`: build the client with a `name` (the metric label), credentials and a `DailyQuota(..., track_metrics=False)` if the API is paid.
5. **Tool**: if it can be slow, run its work through `DeferredJobs.run(tool, ctx, work)`. Return the output when `value` is set; when `job_id` is set, return a "still working" answer that carries the `job_id`. Register a decoder if the stored value isn't the tool's output. Add the tool to `MCP_TOOL_DEADLINES`.
6. **Guard rails**: per-tool rate limit, tool catalog row, contract test, eval cases (including a "no tool" case), a threat-model row for the new downstream, and a data-handling row for what it receives.

## Is it scalable?

Partly. Job **state** is shared, but the **work** runs in-process.

| Aspect | Today | Scales? |
|---|---|---|
| Job and result state | Redis (`MCP_REDIS_URL`) with a TTL; any replica can answer `get_job_result` | ✅ Across replicas. Without Redis it's single-instance only |
| Where the work runs | An asyncio task in the replica that took the call | ⚠️ Stopped if that replica restarts or is redeployed: it gets `MCP_JOB_DRAIN_S` (15 s) to finish, then reads as `failed` ("try again"); a crash is caught by the lease (job timeout + 5 s). The work itself is not resumed |
| Concurrency | `MCP_VOICE_MAX_JOBS` per replica (default 100); past it, a spoken retry offer | ✅ Bounded; grows with replicas |
| Cancel | Stops the task on its own replica; on another replica it marks the job cancelled and the result is discarded | ⚠️ The downstream call may still finish on the original replica |
| Daily quota | `DailyQuota` counts per replica | ⚠️ N replicas allow up to N × the limit. Use a Redis counter for a shared budget |
| Circuit breaker | Per replica | ✅ Fine: each replica protects itself |
| Rate limits | Redis token buckets, shared | ✅ |

**When to go further:** if jobs run longer than a deploy takes, must survive restarts, or need a strictly shared quota, move the work out of the request process. Push jobs onto a queue (Redis Streams, SQS, Celery) and run workers. The `BackgroundJobs` interface (run, status, cancel) and the job records in Redis can stay the same. Only `run` changes, from "start a task here" to "enqueue". Until then, in-process jobs avoid running and operating a separate worker fleet.
