# 0001: Internal-only exposure, no auth at launch

**Status:** Accepted · 2026-11-29

## Decision
The server is reachable only from the internal network (private ingress or VPN). It has no authentication until Phase 4. Every tool is read-only until auth exists.

## Why
Without auth, network reachability is the only access control. Keeping the server internal and read-only limits the worst case to internal users reading catalog data.

## Consequences
- Binds to `127.0.0.1` by default. Set `MCP_HOST=0.0.0.0` only inside a private network.
- Rate limits key on client IP plus an optional `X-Client-Id` header. Both can be faked, so they guard against accidents, not attackers.
- No write, delete, send or pay tools until [Phase 4](../mcp-server-roadmap.md#phase-4-trust-authentication).
