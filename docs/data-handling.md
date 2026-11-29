# Data Handling

## What gets logged
Each HTTP request and each tool call writes one JSON line to stdout containing:
- Timestamp, request ID, client key (IP plus optional client ID), method, path, status, latency
- The same `request_id` on every line of a request (from the caller's `X-Request-Id` if valid, otherwise generated)
- Tool name, outcome (`ok`, `tool_error`, `unavailable`, `cancelled`, `error`) and **redacted** arguments

## Redaction rules (`src/mcp_server/infrastructure/logging_setup.py`)
- Keys named `password`, `token`, `secret`, `api_key`, `authorization`, `email` or `phone` are replaced with `[REDACTED]`
- String values longer than 200 characters are truncated
- Tool results are **never** logged, only their outcome

When a tool adds a field that may hold personal data, add its name to `REDACT_KEYS` in the same change.

## Retention and access (to confirm with the platform team)
| Data | Retention | Who can read |
|---|---|---|
| Access and tool-call logs | 30 days | Service owners, on-call |
| Metrics (Phase 2) | 13 months | Engineering |
| Traces (Phase 2) | 7 days | Service owners, on-call |
| Voice jobs and results: owner, SKUs, parsed search words, the spoken answer (decision 0013) | `MCP_VOICE_RESULT_TTL_S`, default 5 min, then deleted by Redis | The server only; never returned to another caller |

## Secrets
Secrets come from environment variables injected by the secret manager. None are stored in code or in the image, and none are ever returned to clients.

## Audit log
`mcp_server.audit` (decision 0011) records one line per `tools/call`, `resources/read` and `prompts/get`: request ID, subject (`sub`), OAuth client ID, client key (IP), method, tool/resource name and HTTP status. No arguments, values or tokens. The subject is personal data when it identifies a person: route this logger to a store with access control, and keep it as long as security investigations need (proposed: 1 year), separately from the access log.
