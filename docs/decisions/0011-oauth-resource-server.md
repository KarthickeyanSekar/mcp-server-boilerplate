# 0011: OAuth 2.1 resource server, scopes per request, staged migration

**Status:** Accepted · 2026-11-29 · Implements Phase 4 identity; amends [decision 0001](0001-exposure-and-auth.md) (no auth at launch)

## Context
The server has no identity: rate limits key on IP (spoofable behind NAT, threat T8), the Redis tools are readable by anyone on the network (T13), and write tools are blocked until auth exists. The MCP authorization spec makes an MCP server an **OAuth 2.1 resource server**: it validates access tokens issued by an authorization server it trusts and advertises that server via **protected resource metadata** (RFC 9728). Clients already in use send no tokens, so switching auth on in one step would break them.

## Decision
- **Resource server only.** The server validates tokens; it never issues them or stores credentials. Any OAuth 2.1 / OIDC provider works (Entra ID, Okta, Auth0, Keycloak, …): set `MCP_AUTH_ISSUER`, `MCP_AUTH_JWKS_URL` and `MCP_AUTH_RESOURCE_URL`.
- **Token validation** (`infrastructure/jwt_verifier.py`): JWT signature against the issuer's JWKS; asymmetric algorithms only (`MCP_AUTH_ALGORITHMS`, default `RS256,ES256`; HS* and `none` refused); exact `iss`; `aud` must be this server's `MCP_AUTH_RESOURCE_URL` (RFC 8707 audience binding, so a token for another API is useless here); `exp`, `sub` required; 30 s leeway. Keys cached 10 min; an unknown `kid` refreshes the key set at most once a minute. JWKS and issuer URLs must be https. Tokens are never logged or echoed.
- **Discovery:** `GET /.well-known/oauth-protected-resource[/mcp]` returns `resource`, `authorization_servers`, `scopes_supported`. Every 401 carries `WWW-Authenticate: Bearer resource_metadata="…"`, so MCP clients can start the OAuth flow on their own; invalid tokens add `error="invalid_token"`, missing scopes return **403** `error="insufficient_scope", scope="…"`.
- **Scopes per request** (`application/authorization.py`): `catalog:read` for catalog tools, resources and prompts; `redis:read` for Redis tools, `redis://` resources and the Redis prompt; `redis:write` reserved for write tools. Listing and discovery need only a valid identity. Checked in the HTTP guard before the request reaches the SDK.
- **Rate limits key on the user** (`user:<sub>`) when a valid token is present, instead of the IP. Requests without a valid token stay limited by IP, including invalid-token attempts.
- **Audit log:** one `mcp_server.audit` line per `tools/call`, `resources/read` and `prompts/get`: request ID, subject (or `anonymous`), OAuth client ID, client key, method, target, HTTP status. Separate logger so it can be routed and retained separately ([data-handling.md](../data-handling.md)).

## Migration plan (no breaking cutover)
`MCP_AUTH_MODE` moves through three stages; each is a config change, not a release:

| Stage | Mode | Behaviour | Move on when |
|---|---|---|---|
| 0 | `off` (default) | Today: no auth | Authorization server chosen; app registration and scopes created |
| 1 | `optional` | Tokens verified when sent (bad token → 401). Anonymous callers keep `MCP_AUTH_ANONYMOUS_SCOPES` (default `catalog:read,redis:read`). Audit log shows who is still anonymous. | Audit log shows no `anonymous` callers for 2 weeks, or remaining clients have been contacted |
| 2 | `optional`, `MCP_AUTH_ANONYMOUS_SCOPES=catalog:read` | Redis data needs a token; catalog stays open | Same signal for catalog callers |
| 3 | `required` | Every MCP request needs a valid token. **No-auth path retired** (Phase 4 exit). | — |

Rollback at any stage: set the previous mode. Clients migrate by adding an OAuth client registration and sending `Authorization: Bearer …`; MCP clients that implement the spec discover everything from the 401.

## Alternatives considered
- **API keys:** simpler, but no standard discovery, no expiry or scopes, and the MCP spec standardises on OAuth.
- **Authorization server inside this service:** the SDK supports it, but it means storing credentials and running login UI; an existing IdP does this better.
- **The SDK's `RequireAuthMiddleware`:** all-or-nothing, so no `optional` stage; it also runs after our rate limiting, so limits couldn't key on the user.
- **Token introspection (RFC 7662):** works for opaque tokens but adds a network call per request; JWT validation is local. Can be added behind the same `TokenVerifier` port if an IdP issues opaque tokens.

## Consequences
- Write tools are now possible (Phase 4) once their own safeguards exist; anonymous callers can never get `redis:write`.
- `MCP_AUTH_RESOURCE_URL` must be the exact URL clients use; a mismatch rejects every token (audience).
- The cache hint for `tools/list` stays `public`: the tool list does not depend on the caller.
- Identity is per user, so per-user abuse is traceable; the IP is still logged for network-level blocking.
