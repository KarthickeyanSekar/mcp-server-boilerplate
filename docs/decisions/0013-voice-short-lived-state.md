# 0013: Short-lived voice state: background searches and result handles

**Status:** Accepted · 2026-11-29 · Amends [decision 0002](0002-stateless-transport.md) (no server-side sessions); implements [voice spec](../specs/voice-ready-server.md) R5, R6, R10

## Context
Voice callers can't wait in silence: past about 2 seconds a call sounds broken. A slow downstream must not block the reply, and callers refer back to earlier answers ("tell me about the second one"). Both need a little state between tool calls, which decision 0002 avoided.

## Decision
- **No MCP sessions.** The transport stays stateless with JSON responses. State lives in a `ShortLivedStore` port: Redis (`MCP_REDIS_URL`, keys `mcp:voice:*`) when configured, so any replica can answer, otherwise in memory (one instance only).
- **Everything expires.** Jobs and results are kept for `MCP_VOICE_RESULT_TTL_S` (default 300 s). A background search runs for at most `MCP_VOICE_JOB_TIMEOUT_S` (30 s); at most `MCP_VOICE_MAX_JOBS` (100) run at once per instance. Past that, the caller gets the spoken retry offer from 0.8.0.
- **Slow searches become jobs.** If `find_products` misses `MCP_VOICE_DEADLINE_S`, the search keeps running, and the reply says "still looking" with a `job_id`. `get_find_result` checks it; `cancel_find` stops it.
- **Result handles.** Answers with items carry a `result_id`; `describe_match(result_id, choice)` answers follow-ups without a new search. Only SKUs are stored, and details are read fresh.
- **Owner binding.** Each job and result is bound to the verified caller (`user:<sub>`). Another caller gets "not found", which doesn't reveal that it exists. Anonymous callers share one owner, so their ids are protected only by being unguessable (96 random bits).
- **Cancel across replicas.** A cancel on another instance marks the job cancelled; the running instance discards the result when it finishes. The downstream call itself only stops on the instance that runs it.
- **Annotations.** `cancel_find` is the only tool with `readOnlyHint: false`. It changes the caller's own search, never catalog data.

## Consequences
- Rate-limit Redis now also holds voice state. It is small and expires on its own, and the model can't read it (decision 0007).
- With in-memory storage and more than one replica, a follow-up can reach the wrong instance and get "not found". Set `MCP_REDIS_URL` before running more than one replica.
- Parsed search words (`understood.terms`) and SKUs sit in Redis for up to 5 minutes ([data handling](../data-handling.md)).
- New threat T21: reading or cancelling another caller's job or result.
