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
  4. Stop the old replicas with a 25 s grace period; the app drains in-flight requests for 20 s on SIGTERM and a stopped container leaves Docker DNS. nginx is not reloaded: a reloaded worker briefly resolves only the old replicas, which caused 502s in testing; the 10 s DNS refresh plus retries covers the gap.
  5. nginx retries any request that can't reach a replica, or is cut off, on the next one (`proxy_next_upstream error timeout http_502 http_503 non_idempotent`, 4 tries, `max_fails=0`). Retrying POSTs is safe because reads are read-only and the Redis write tools are idempotent ([decision 0012](0012-guarded-redis-writes.md)).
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
- **nginx retries POSTs (`non_idempotent`)** so a deploy drops almost no requests (measured at ~7 req/s over 4 back-to-back rollouts: 1 failure in 1,370 requests, when a rollout started 4 s after the previous one: a just-started replica is in Docker DNS before it listens). This is safe because every tool is read-only or idempotent ([decision 0012](0012-guarded-redis-writes.md)): **a non-idempotent tool must not ship without removing `non_idempotent` or adding idempotency keys**. Long requests over 20 s can still be cut off by a deploy.
- Earlier drain designs measured 1–2 failed requests per rollout: disconnecting old replicas from the network hung requests in flight on them, and a single failed connect marked the upstream down (`max_fails=1`).
- **The VM needs read access to GHCR** (a pull token) and must stay on the private network; `/metrics` and port 8000 are never published (threat T16).
- **CI/CD:** CI publishes every green `main` build to GHCR as `ghcr.io/<owner>/mcp-server:<short-sha>` (and `:main`). The `Deploy` workflow then ships `deploy/` to the VM over SSH (host key pinned via `VM_KNOWN_HOSTS`) and runs `deploy.sh` with that tag, using the job's short-lived token to pull. It is skipped until the `production` environment has the VM secrets; add required reviewers there to gate deploys. Manual runs take any published tag, which is also the rollback.
- Moving to a managed platform later reuses the same image, health endpoints and drain behaviour; only `deploy/vm/` would be replaced.
