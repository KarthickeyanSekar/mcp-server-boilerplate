# Spec: Client-aware behaviour (client profiles)

**Status:** Proposed · updated 2026-11-30 · Target 0.12.0 (0.10.0 and 0.11.x have shipped) · Implements voice spec [R13](voice-ready-server.md)
**Owner:** TBD · **Related:** [decision 0011](../decisions/0011-oauth-resource-server.md) (OAuth), [threat model](../threat-model.md), [versioning](../versioning.md)

## Problem
Different clients need different behaviour from the same server. A voice agent needs short spoken answers, tight deadlines and the voice tools. A chat assistant or IDE agent (Claude Desktop, Cursor, an internal bot) needs fuller results and longer deadlines, and may not want the voice tools at all. Today every caller gets the same tool list, limits and deadlines. The only per-client split is the rate-limit key.

## Goals
- Identify the calling client on every request. The server stays stateless, so there is no session to remember it in.
- Choose a **profile** per client that sets which tools it sees, its deadlines, its output caps, how verbose it is and its rate limits.
- Keep tool names and schemas unchanged. Profiles choose behaviour within the existing contract, so this is a minor release with no breaking change.

## Non-goals
- No `channel` argument on tools. Voice keeps its dedicated tools (voice spec, Approach).
- No sniffing for specific vendors in code. The mapping from client to profile is configuration.
- No new auth mechanism. Trusted identity comes from the OAuth token we already validate.

## How the server identifies the client
The signals are checked in order of trust. The first one that maps to a profile wins.

| # | Signal | Where it comes from | Trust | May be used for |
|---|---|---|---|---|
| 1 | Token `client_id` / `azp` claim | `Principal.client_id` (already parsed in `domain/auth.py`) | **Trusted**: signed by the issuer | Anything, including raising limits and tool visibility |
| 2 | Token scope such as `profile:voice` | Issuer grants it | Trusted | Choosing a profile when the issuer has no client ID per app |
| 3 | `clientInfo.name` / `version` in the request `_meta` (or legacy `initialize`) | Sent by the client | **Untrusted**: easy to spoof | Presentation only: verbosity, default page size |
| 4 | `User-Agent` header | Client or proxy | Untrusted | Metrics labels only |
| — | Nothing matches | — | — | The `default` profile (today's behaviour) |

**Security rule (new threat T21, client spoofing):** an untrusted signal may only make behaviour *stricter* or change presentation. It can never raise a rate limit, extend a deadline beyond the default, reveal extra tools or grant scopes. Rows 1 and 2 are the only way to get more. With `MCP_AUTH_MODE=off`, only rows 3 and 4 are available, so profiles can only tighten limits or change presentation.

## Profile contents
The file is JSON, parsed with the standard library, so no new dependency or lock-file change is needed. YAML was considered and dropped: it would add PyYAML to both lock files for a file that changes rarely.

```json
{
  "profiles": {
    "default": {},
    "voice": {
      "tools": ["find_products", "get_product"],
      "deadline_s": 1.5,
      "max_items": 3,
      "verbosity": "spoken",
      "rate_limits": {"find_products": 60}
    },
    "chat": {
      "hide_tools": ["find_products"],
      "deadline_s": 10,
      "max_items": 20,
      "verbosity": "full"
    }
  },
  "match": [
    {"client_id": "voice-agent-prod", "profile": "voice"},
    {"scope": "profile:voice", "profile": "voice"},
    {"client_name": "claude-ai", "profile": "chat"}
  ]
}
```
`MCP_CLIENT_PROFILES_FILE` points at it, e.g. `deploy/client-profiles.json`. `tools` is an allow-list for `tools/list` (calls to other tools get a "not available for this client" error) and `hide_tools` is a deny-list; a profile sets one or the other, not both. In `match`, `client_id` and `scope` rows are trusted; `client_name` rows are untrusted and change presentation only. The first matching row wins.
Profile values are clamped to the server-wide caps in `config.py`. A profile can never exceed `MCP_MAX_RESULTS`, the global rate limit or the body limit.

## Design (follows the layer rules)
| Layer | Change |
|---|---|
| `domain` | Frozen dataclasses `ClientProfile` and `ClientIdentity` (`client_id`, `scopes`, `client_name`, `trusted: bool`). Port `ProfileResolver`. New error `ToolNotAvailableForClient` (a `DomainError`) whose message names the tool to use instead |
| `application` | `resolve_profile(identity) -> ClientProfile` applies the trust rule and clamps values to the caps. Services take a profile, not raw config, for deadline, caps and verbosity |
| `infrastructure` | `FileProfileResolver` loads the JSON file once at start-up and refuses to start on unknown tools or bad values. The parsed result is cached in memory. Nothing is stored in Redis, so the server stays stateless |
| `interface` | Middleware builds `ClientIdentity` from the principal, `_meta.clientInfo` and headers, then sets it in a request context var. `tools/list` is filtered by profile. Tool handlers read the profile from the context. The rate-limit key becomes `profile:client` |
| `config.py` | `MCP_CLIENT_PROFILES_FILE` (default empty, meaning every caller gets the `default` profile). Also add it to `.env.example` and the README table |
| `bootstrap.py` | Wires the resolver |

**Observability:** add a `profile` label to the tool metrics. Profile names come from config, so the label has low cardinality. Raw client names never become label values. The audit line records `client_id` and `profile`. Unknown `clientInfo.name` values are logged at debug level only and truncated (data-handling rules).

**Caching:** the response cache key gains the profile name. Without it, a voice caller could get a cached chat-sized answer.

**Filtering `tools/list`:** hiding a tool changes what a model sees, so rerun the paid evals for each profile. Even when a tool is hidden, a call to it is rejected rather than run. Hiding a tool is not access control (that is what scopes are for), but it stays consistent.

## Rollout
1. **0.12.0-a, measure only:** resolve the identity, then log and label metrics with the profile that *would* apply. Behaviour does not change. Run it for a week to see which clients actually call us.
2. **0.12.0-b, presentation:** apply verbosity and caps from profiles.
3. **0.12.0, full:** apply tool visibility, deadlines and per-profile rate limits, trusted signals only.

## Tests
- Contract: the `default` profile produces exactly today's `tools/list` (no breaking change).
- Spoofing: a `clientInfo.name` that matches a voice profile, with no trusted signal, cannot raise limits or reveal tools (T21).
- Clamping: a profile value above a global cap is clamped. A bad profile file stops start-up.
- Cache: the same query under two profiles produces two cache entries.
- Evals: per-profile suites, each with a "no tool should be called" case. Run them dry first. Paid runs need approval.

## Docs to update when built
Changelog (**Added**, minor bump), README configuration table, [tool-catalog](../tool-catalog.md) (a column for which profiles see each tool), threat model (T21), a decision record `0016-client-profiles.md` (0013 is taken by voice state), the roadmap release row and the voice spec (R13 done).

## Open questions
1. Does our OAuth issuer put a stable client ID per app (`azp` or `client_id`) in the access tokens? If not, use profile scopes (row 2).
2. Which clients do we actually have today, and what should each one get? Step 1 of the rollout answers this with data.
3. Should a hidden tool return "not available for this client" or look like an unknown tool? Proposed: the explicit error, because it tells the model what to do next.

## Resolved
- **File format (2026-11-30):** JSON, not YAML, to avoid a new dependency (see Profile contents).
- **Target release (2026-11-30):** moved from 0.10.0 to 0.12.0; the rollout steps are renumbered to match.
