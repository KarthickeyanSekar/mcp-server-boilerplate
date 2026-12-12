# Feature spec: voice-ready MCP server

**Status:** In progress · 2026-11-29 · 0.7.0 to 0.10.0 released (R2, R4, R5, R6, R7 pattern, R9, R10, R12 voice outcomes)

## Summary

Add server-level capabilities so any MCP client, voice agents first, gets answers it can speak, inside a latency budget, even when a downstream API is slow or the input is ambiguous.

Today the server returns small, paginated, structured output built for text agents. Voice clients (OpenAI Realtime, Azure Voice Live, LiveKit, Pipecat, Vapi) break it in four ways:

- **Shape:** lists and IDs read aloud are unusable; callers need 1 to 3 options and a sentence.
- **Latency:** more than about 2 seconds of silence feels broken; a third-party API such as Amadeus flight search can take 5 to 10 seconds.
- **Input:** speech-to-text turns "AB-1234" into "a b twelve thirty four", and "New York" means three airports.
- **Follow-ups:** "the second one" needs a reference to earlier results, which a stateless server lacks ([decision 0002](../decisions/0002-stateless-transport.md)).

## Goals, non-goals and metrics

**Goals**

- Every tool can answer in a voice-friendly shape without per-tool hacks.
- No tool call leaves a voice caller in silence past its latency budget.
- Ambiguous input produces a clarifying question, not a guess or an error.
- Slow downstream APIs are isolated behind one reusable pattern.

**Non-goals**

- Speech-to-text, text-to-speech or audio handling: the voice platform owns those.
- Any vendor-specific integration (e.g. Amadeus flight search). This is a boilerplate: it ships the generic capability ([slow downstreams](../slow-downstreams.md)), and integrations are built on it.
- New write tools. Writes follow [decision 0012](../decisions/0012-guarded-redis-writes.md) (two-step confirmation), which voice must not shortcut.

**Success metrics** (proposed targets, to confirm)

| Metric | Target |
| --- | --- |
| p95 tool latency, voice channel | < 1.5 s |
| Calls ending in timeout with no response | < 1% |
| Voice eval pass rate (dry-run suite) | ≥ 90% |
| Clarification on ambiguous eval cases | ≥ 95% |
| Voice responses with ≤ 3 items | 100% |

## Users and scenarios

| Client | How it connects | What it needs most |
| --- | --- | --- |
| Voice agent on your backend (LiveKit, Pipecat, Vapi) | Its own MCP client calls `/mcp`, can stay on a private network | Short spoken answers, latency budget, clarification |
| Platform-hosted voice (OpenAI Realtime, Azure Voice Live) | Platform calls a public `server_url` with a bearer token ([decision 0011](../decisions/0011-oauth-resource-server.md)) | Same as above, plus a token the platform can send in `headers` |
| Chat agents and Claude tools | MCP client over Streamable HTTP | Structured output and pagination (today's behaviour) |

**Scenarios**

1. A caller asks "do you have the blue running shoe in size 10?" The agent gets one spoken sentence and up to 3 matches.
2. A caller says "flights from New York to Frankfurt Friday". The server asks which New York airport, or searches all three and says so.
3. A downstream search takes 8 seconds. Within 1.5 seconds the agent hears "still searching", keeps talking, and fetches the result later.
4. The caller says "tell me more about the second one". The agent resolves it from a result handle without repeating the search.

## Requirements

**Approach (revised 2026-11-29):** voice gets dedicated tools, not a `channel` flag on every tool. `find_products` already exists as the voice twin of `search_products`: spoken input, a `speak` sentence, at most 3 items. Separate tools keep chat output untouched (no breaking change) and let each voice tool have its own description, limits and deadline. Where the table says "voice responses", read "voice tools".

**Already built before this spec:** R1 and R3 for product search (`find_products`: spoken numbers, fuzzy matching, `price_spoken`, ≤ 3 items) and a spoken R9 message when the catalog is unreachable.

P0 is needed for voice to work at all, P1 makes it feel natural, and P2 can wait for real usage data.

| ID | Priority | Capability | Acceptance criteria |
| --- | --- | --- | --- |
| R1 | P0 | Voice-shaped responses | Voice tools (see Approach) return responses that hold ≤ 3 items and a `spoken_summary` under 40 words, with no raw IDs in the summary. Chat output is unchanged. |
| R2 | P0 | Clarification response | Ambiguous input returns `needs_clarification`, one `question` and ≤ 4 `options`, never a guess. Covered by eval cases. |
| R3 | P0 | Spoken-input tolerance | Spelled-out codes, number words and near-matches resolve to the right record; each match carries a confidence score. |
| R4 | P0 | Latency budget | Each call has a deadline (configurable; default 1.5 s voice, 10 s chat). At the deadline the tool returns partial data or a "still working" status, never silence. |
| R5 | P0 | Background jobs for slow work | Generic start/check pattern: job ID, status (`pending`, `done`, `failed`, `expired`), short expiry, stored in Redis under the key prefix. Any slow tool can opt in. Jobs are bound to the caller's `sub`. |
| R6 | P1 | Result handles | Results carry short references (`r1`–`r3`) valid for a few minutes, bound to the caller, so follow-ups work without a new search. |
| R7 | P1 | Partial results | Fast fields return now; slow fields are marked `pending` and filled by a later call. |
| R8 | P1 | Freshness metadata | Every response carries `as_of` and `source` (`cache` or `live`). |
| R9 | P1 | Actionable degradation | Downstream failures raise `DownstreamUnavailable` with what the agent should say or offer next. |
| R10 | P1 | Cancellation | A `cancel_job` call stops downstream work when the caller says "never mind" or hangs up. Progress notifications are out: JSON-only transport has no stream to push them ([decision 0002](../decisions/0002-stateless-transport.md)). |
| R11 | P2 | Voice prompt and resources | An MCP prompt that sets voice behaviour (announce lookups, ≤ 3 options, confirm before committing); static reference data exposed as resources. |
| R12 | P2 | Per-channel observability | Latency p50/p95, timeout rate and clarification rate split by tool (voice vs chat tools). |
| R13 | P2 | Per-client profiles | Budgets, limits and verbosity per authenticated client (`sub` or client ID). Designed in the [client profiles spec](client-profiles.md); target 0.12.0. |

## Layer placement

| Layer | Additions |
| --- | --- |
| `domain` | `Channel`, `Clarification`, `Job` and `ResultHandle` models; `JobStore` and `HandleStore` ports; `ClarificationNeeded` error |
| `application` | Response shaping policy (R1, R7, R8), fuzzy matching (R3), deadline handling (R4), job service (R5, R10) |
| `infrastructure` | Redis job and handle stores with TTL; deadline-aware wrappers over `resilience.py` |
| `interface` | Voice tools with a shared voice output shape, `get_job_result` and `cancel_job` tools, voice prompt |
| `config.py` | `MCP_VOICE_DEADLINE_S`, `MCP_CHAT_DEADLINE_S`, `MCP_JOB_TTL_S`, `MCP_HANDLE_TTL_S` |

## Constraints, risks and open questions

**Constraints**

- R5 and R6 introduce short-lived server state, which conflicts with [decision 0002](../decisions/0002-stateless-transport.md). The state lives in Redis, so any instance can still serve any request, but it needs its own decision record.
- Adding output fields (`spoken_summary`, `as_of`) is additive. Changing default output for existing tools is breaking ([versioning](../versioning.md)), so voice shaping lives only in voice tools.
- Tool description and prompt changes alter model behaviour: rerun the paid evals before release.

**Risks**

- Jobs and handles are new targets for cross-caller access. Bind both to the verified `sub` and update the [threat model](../threat-model.md).
- Background jobs that call paid downstream APIs can drain quota. Each start tool needs its own rate limit.
- `spoken_summary` text built from catalog data is model input; treat it like any other returned data (prompt injection, threat T14).

**Open questions**

- Which existing tools are actually slow? Measure p50/p95 before building R5.
- Do target voice platforms honour MCP structured output, or only text content?
- Which tool-call timeouts do OpenAI Realtime and Azure Voice Live apply? Confirm in their docs.

## Build and release plan

**Recommendation:** ship in four minor releases from today's 0.6.0, stateless pieces first. Every release is additive (minor bump per [versioning](../versioning.md)), and voice behaviour lives in voice tools only, so chat tools never change. Don't build background jobs (R5) until measurement shows a tool that needs them.

| Release | Ships | Why this order | Gate to release |
| --- | --- | --- | --- |
| 0.7.0 · Measure and test (built) | Voice outcome metric (latency already per tool); R2 on `find_products`; voice-style dry-run eval cases | Cheapest test of the riskiest assumption: that output shape, not speed, is the main voice failure. Metrics show which tools are slow | Dry-run evals pass; before/after voice eval comparison recorded; paid evals rerun (descriptions changed) |
| 0.8.0 · Voice P0, stateless (built: R4; R8 deferred until the cache reports hit or miss) | R1–R4 on all tools; R9 actionable errors; R8 freshness fields; `MCP_VOICE_DEADLINE_S` / `MCP_CHAT_DEADLINE_S` | Fixes most voice failures without touching the stateless design | Voice eval pass ≥ 90%; voice p95 < 1.5 s on the existing tools; contract tests for the new envelope |
| 0.9.0 · Short-lived state (released: [decision 0013](../decisions/0013-voice-short-lived-state.md)) | Decision record; R6 result handles; R5 jobs and R10 `cancel_find` as a reusable framework, bound to `sub`, with per-tool rate limits | Biggest design change, so it ships alone and only when a slow tool exists (0.7.0 data or a planned downstream) | Threat model updated (cross-caller access, quota draining); fakeredis tests for TTL and caller binding; rolling deploy verified with jobs in flight |
| 0.10.0 · Slow downstreams, generalized (released: [decision 0014](../decisions/0014-downstream-http-and-deferred-tools.md)) | `DownstreamHttpClient` for any third-party API, `HttpProductRepository` example, deferred calls for any tool (`MCP_TOOL_DEADLINES`, `get_job_result`), [slow-downstreams guide](../slow-downstreams.md). No vendor-specific (e.g. flight) tools: this is a boilerplate | Any tool can be slow, so the capability belongs in the framework, not in one integration | Timeouts never exceed the deadline; circuit breaker tested; eval case for `get_job_result` |

P2 items R11 (voice prompt) and R13 (per-client profiles) follow once 0.8.0 per-channel metrics show where they help.

**In every release:**

- Update `CHANGELOG.md` under **Unreleased**, plus `config.py`, `.env.example` and the README table for new settings.
- Add a `docs/tool-catalog.md` row, a contract test, eval cases and a rate limit for any new tool.
- Pytest and ruff must pass, then the `test` and `image` checks on the pull request.
- Deploy to one VM first, compare voice metrics for a day, then roll out.

**Rollback:** each release is additive and confined to voice tools. Rolling back means redeploying the previous image; chat tools see no change either way.

## References

- [OpenAI: Realtime with MCP tools](https://developers.openai.com/api/docs/guides/realtime-mcp)
- [Microsoft: Voice Live overview](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/voice-live)
- [Microsoft: Voice Live API reference 2026-04-10](https://learn.microsoft.com/azure/ai-services/speech-service/voice-live-api-reference-2026-04-10)
- [LiveKit: Understand and improve agent latency](https://livekit.com/blog/understand-and-improve-agent-latency)
- [Hugging Face: Voice agent latency playbook](https://huggingface.co/blog/dvalle08/voice-agent-latency-playbook)
