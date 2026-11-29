# 0003: Python MCP SDK 2.x, containerized

**Status:** Accepted (hosting target still open) · 2026-11-29

## Decision
- Python with the official `mcp` SDK 2.x (`MCPServer`, formerly FastMCP), served by Uvicorn
- Packaged as a Docker image that runs as a non-root user
- Hosting target: **to be decided** (Kubernetes, ECS or Cloud Run all work, since the server is stateless). Health endpoints `/healthz` and `/readyz` are ready for any of them.

## Consequences
- SDK 2.x APIs differ from 1.x (`mcp.server.fastmcp` no longer exists). Pin `mcp>=2.3,<3`.
- Rate limiting is in-process for Phase 1. Moving to Redis or the gateway is a Phase 2 task, needed as soon as there are 2+ instances.
