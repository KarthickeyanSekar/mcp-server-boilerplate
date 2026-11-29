# 0009: Rolling deploy on a single Docker VM

**Status:** Accepted · 2026-11-29 · Narrows the open hosting question in [decision 0003](0003-stack-and-hosting.md) for the first internal environment; does not rule out Kubernetes, ECS or Cloud Run later

## Context
Phase 2 needs a deployed internal environment, but no platform (Kubernetes, ECS, Cloud Run) has been chosen. Waiting for one blocks the Phase 2 exit (deployed, abuse tests, 2 weeks of SLOs). The server is stateless and already runs as a compose stack (nginx → 2+ replicas → Redis), so a single VM with Docker can host it now, if deploys don't drop requests.

## Decision
- **Target:** one Linux VM running Docker Compose, using `deploy/docker-compose.yml` plus the override `deploy/vm/docker-compose.vm.yml`.
- **Images come from GHCR**, tagged by commit (`MCP_IMAGE=<repo>:<tag>`). Nothing is built on the VM; `pull_policy: missing` and `--no-build` enforce it.
- **Zero-downtime rolling deploy** with `deploy/vm/deploy.sh <tag>`:
  1. Start the new replicas beside the old ones (scale up, `--no-recreate`).
  2. Wait up to `HEALTH_TIMEOUT_S` (90 s) for Docker health checks. If any new replica fails, remove the new ones and keep the old: automatic rollback.
  3. Wait 12 s so nginx, which re-resolves Docker DNS every 10 s (`server mcp:8000 resolve`), adds the new replicas.
  4. Disconnect the old replicas from the network so they leave DNS, then gracefully reload nginx so no worker reuses a keepalive connection to them.
  5. Stop the old replicas with a 25 s grace period; the app drains in-flight requests for 20 s on SIGTERM.
- **Rollback later** = run the script again with the previous tag.
- **Fixed network:** subnet `172.28.0.0/24`, nginx at `172.28.0.10`. `MCP_TRUSTED_PROXIES` is that exact IP, so only nginx's `X-Forwarded-For` is trusted (client identity for rate limits, threat T3).
- **Upstream keepalive timeout 4 s**, below Uvicorn's 5 s, so nginx never reuses a connection the app is closing (otherwise: sporadic 502 "connection reset by peer").
- **Host hygiene:** `restart: unless-stopped` everywhere; json-file logs rotated at 20 MB × 5.
- **Monitoring is not part of this stack.** Each VM is a scrape target of the shared stack ([decision 0010](0010-shared-observability-stack.md)).

## Alternatives considered
- **Recreate in place** (`docker compose up -d` with the new image): simplest, but every deploy drops requests while containers restart.
- **Blue-green with two full stacks:** clean cutover, but needs a second nginx or port switch and twice the memory on one VM. Rolling gives zero downtime with less.
- **Wait for Kubernetes/ECS:** blocks Phase 2 on a decision that isn't needed to run a stateless service internally.

## Consequences
- **One VM is a single point of failure.** Replicas protect against an app crash, not a host failure. Acceptable for an internal environment; revisit before any SLO that needs host redundancy.
- **nginx does not retry a POST that fails mid-flight**, which is why old replicas leave DNS and drain before they stop. Long requests over 20 s can still be cut off by a deploy.
- **The VM needs read access to GHCR** (a pull token) and must stay on the private network; `/metrics` and port 8000 are never published (threat T16).
- **CI does not deploy yet.** Someone runs `deploy.sh` with a tag that passed CI. Automating it (CI → SSH or a runner on the VM) is a follow-up.
- Moving to a managed platform later reuses the same image, health endpoints and drain behaviour; only `deploy/vm/` would be replaced.
