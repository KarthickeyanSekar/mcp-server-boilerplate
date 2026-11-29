# 0002: Stateless Streamable HTTP with JSON responses

**Status:** Accepted · 2026-11-29

## Decision
Use `stateless_http=True` and `json_response=True`. There is one `POST /mcp` endpoint, no `GET` SSE stream and no server-side sessions.

## Why
- Any instance can serve any request, so scaling out needs no sticky sessions or Redis session store.
- No long-lived connections, so there's no need for proxy buffering changes, SSE idle timeouts or connection-count limits.
- The current tools are short request/response calls. None needs messages pushed from the server.

## Consequences
- No server-initiated notifications, sampling or elicitation. Revisit this if a tool needs progress updates (Phase 3).
- Load balancer timeouts must be longer than the slowest tool's time budget (10 s downstream timeout).
