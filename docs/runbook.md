# Runbook

**Service:** product-catalog MCP server · **Owner:** _to assign_ · **On-call:** _to assign_
**Dashboards:** Grafana "MCP server: traffic" (`deploy/observability/grafana/dashboards/mcp-traffic.json`; see [Dashboard](#dashboard)) · metrics at `/metrics` (internal only) · **Alerts:** `deploy/observability/prometheus-alerts.yml`

## Quick reference

| Need | Action |
|---|---|
| Is it up? | `curl -s http://<host>/healthz` returns `{"status":"ok"}` |
| Can it serve? | `curl -s http://<host>/readyz` returns `200` (downstream reachable) or `503` |
| Find a request | Every response has an `x-request-id` header. Search nginx logs for `rid=<id>` and app logs for `"request_id": "<id>"`. Callers may send their own `X-Request-Id` (8–128 chars of `A-Za-z0-9._:-`) and it is reused end to end. |
| Key metrics | `mcp_tool_calls_total`, `mcp_tool_call_seconds`, `mcp_rate_limited_total{limiter}`, `mcp_overloaded_total`, `mcp_downstream_circuit_open`, `mcp_cache_events_total`, `mcp_agent_loops_detected_total`, `mcp_downstream_quota_used` |

## Alerts

### High error rate
`MCPHighErrorRate`: more than 2% of tool calls end with `error` or `unavailable`.
1. Split by outcome: `sum by (outcome, tool) (rate(mcp_tool_calls_total[5m]))`
2. `unavailable` means the downstream is failing → see [Downstream outage](#downstream-outage)
3. `error` means a bug → find `"msg": "tool failed"` in the logs; roll back if it started with a deploy

### Slow responses
`MCPLatencyOverSLO`: p95 over 500 ms.
1. Check whether it affects one tool or all of them
2. One tool: check its downstream latency in traces
3. All tools: check `mcp_in_flight_requests` and CPU; [scale out](#scale-out)

### Rate-limit spike or abuse
`MCPRateLimitSpike`: more than 100 rejections/min.
1. Find the top clients: search access logs for `"status": 429` and group by `client`
2. A runaway agent loop (same client, same tool, same arguments): contact the owner or block the client
3. **Block a client:** add a deny rule at the load balancer/WAF for its IP. There's no app-level blocklist in this release.
4. If it's legitimate growth, raise `MCP_CLIENT_RATE_PER_MIN` or `MCP_GLOBAL_RATE_PER_MIN` and redeploy

### Downstream outage
`MCPCircuitOpen`: the circuit breaker has opened after 5 consecutive failures.
1. `/readyz` will return `503`; tools return a "retry in a few seconds" error
2. Check the downstream service's own status
3. The circuit retries one call every 30 s and closes on its own once the downstream recovers

### Instance down
`MCPInstanceDown`.
1. Check the platform's events (OOM kill, failed health check, crash loop)
2. Check the last log lines for a startup error (often bad config in env vars)
3. With 2+ instances, traffic continues on the others; [scale out](#scale-out) if they're near their limit

### Rate-limit Redis down
`MCPRateLimitRedisDown` / `MCPRedisExporterDown`. Servers keep serving, but each replica falls back to its own in-process limits, so a client's effective budget is multiplied by the replica count (threat T3). Logs show `redis rate limiter unavailable, using local fallback`.
1. `MCPRedisExporterDown` only: Redis may be fine. Check the `redis-exporter` container, then that the monitoring host still reaches port 9121
2. Check the Redis container: `docker compose -f deploy/docker-compose.yml ps redis` and its logs (OOM kill, restart loop)
3. Restart it. It keeps no data on disk, so counters start empty, which is safe. Servers reconnect on their own
4. If it stays down during abuse, lower the per-client limits or reduce replicas until Redis is back

### Scale out
`MCPOverloaded`: instances are rejecting requests at `MCP_MAX_CONCURRENCY`.
1. Add instances. The server is stateless; rate limits are shared through Redis.
2. **Redis is required with 2+ instances.** Without `MCP_REDIS_URL`, each instance applies the limits on its own, so the effective limit is multiplied by the instance count.

### Agent loop detected
`MCPAgentLoopDetected`: clients are repeating the same tool call with the same arguments.
1. Find them: search logs for `"msg": "agent loop detected"` and group by `client` and `tool`
2. The client already gets a `429` telling it to stop. Contact the agent's owner: the usual cause is an agent retrying a tool error instead of reading it.
3. Check whether that tool's error message is unclear (see the `outcome` field in `tool_call` logs). A clearer message often fixes the loop.

### Downstream quota exhausted
`MCPDownstreamQuotaNearlyUsed` (80%) / `MCPDownstreamQuotaExhausted`.
1. Tools now return "Daily catalog capacity has been reached". The quota resets at 00:00 UTC.
2. Check whether the spend is legitimate: look at `mcp_tool_calls_total` by tool and the top clients in access logs
3. Cache hit rate: `rate(mcp_cache_events_total{result="hit"}[1h]) / rate(mcp_cache_events_total[1h])`. If it's low, raise `MCP_CACHE_TTL_S`.
4. To raise the cap, change `MCP_DOWNSTREAM_DAILY_QUOTA` and redeploy (this resets today's in-process count)

## Dashboard
`deploy/observability/grafana/dashboards/mcp-traffic.json` is a Grafana dashboard over the `/metrics` series: requests/min, 5xx rate, rejections (429/503), and per tool: calls, outcomes, p95 latency and error ratio; plus rate limits by limiter, agent loops, in-flight requests per instance, cache hit ratio and downstream quota/circuit.

First copy `deploy/observability/.env.example` to `.env` and set `GF_ADMIN_PASSWORD`; Grafana requires a login (threat T17), and compose won't start without it.

One Prometheus and Grafana serve every MCP server ([decision 0010](decisions/0010-shared-observability-stack.md)); they live in `deploy/observability/`, separate from the server stack. Pick a server with the **MCP server** dropdown (the `service` label), or leave it on All.

- **Local:** start the servers (`docker compose -f deploy/docker-compose.yml up --build`), then `docker compose -f deploy/observability/docker-compose.yml -f deploy/observability/docker-compose.local.yml up -d`. Grafana at http://localhost:3000 (log in as `GF_ADMIN_USER`), Prometheus at http://localhost:9090. The `mcp-local` job scrapes each replica directly and loads `prometheus-alerts.yml`.
- **Production:** deploy `deploy/observability/` once. The server replicas and `redis-exporter` don't publish ports outside Docker, so today Prometheus must run **on the server's VM** with `docker-compose.local.yml` (see the [VM deployment checklist](vm-deployment-checklist.md#6-monitoring)). Scraping several VMs from one monitoring host needs the metrics ports exposed on the private network first (follow-up). Command on a dedicated host, once that exists: `docker compose -f deploy/observability/docker-compose.yml up -d`.
- **Add a server:** on the monitoring host, copy `targets/servers.yml.example` to `targets/<name>.yml` and list each replica's private `host:8000` with a unique `service` label. Prometheus picks it up within a minute, no restart. Check http://localhost:9090/targets. Don't open `/metrics` through nginx to make this work (threat T16).
- **Add a server's Redis:** each server stack runs a `redis-exporter` (port 9121, internal only). Copy `targets/redis/redis.yml.example` to `targets/redis/<name>.yml` with the same `service` label as the server.

### Traffic by client
Client IPs are deliberately **not** metric labels (unbounded cardinality without auth). Per-client traffic comes from the JSON access log (`msg: "request"`, field `client` = IP, or IP plus `X-Client-Id`). Top clients and their 429 counts:

```sh
docker compose -f deploy/docker-compose.yml logs --no-log-prefix mcp | grep "^{" | \
  jq -s -r 'map(select(.msg=="request")) | group_by(.client) | map({client: .[0].client, requests: length, rejected: map(select(.status==429)) | length}) | sort_by(-.requests) | .[:10][] | "\(.requests)\t\(.rejected)\t\(.client)"'
```

In production, run the same grouping in your log store. Behind nginx or a load balancer, set `MCP_TRUSTED_PROXIES` or every request shows the proxy's IP.

## Common procedures

**Deploy:** automatic after a green `main` build (CI publishes `ghcr.io/<owner>/mcp-server:<short-sha>`, plus `:<version>` on the first `main` build of each version (never moved afterwards), then the **Deploy** workflow runs `deploy/vm/deploy.sh` on the VM). Manual: **Actions → Deploy → Run workflow** with a tag. First-time VM setup: follow the [VM deployment checklist](vm-deployment-checklist.md). In short: install Docker, create `/opt/mcp-server/.env` (the folder above `deploy/`; compose ignores a `.env` anywhere else) with `MCP_ALLOWED_ORIGINS`, auth and quota settings (`MCP_ALLOWED_HOSTS` is set by compose and can't be overridden there), then add the `production` environment secrets `VM_HOST`, `VM_USER`, `VM_SSH_KEY`, `VM_KNOWN_HOSTS` (`ssh-keyscan <host>`), optional `VM_DIR`.

**In-flight voice jobs during a deploy:** stopping a replica gives its background jobs `MCP_JOB_DRAIN_S` (15 s) to finish, then marks the rest `failed`, so callers on the new replica hear "try again" at once. A replica that dies without a clean stop is covered by the job lease (job timeout + 5 s). Check after a deploy: no `background jobs stopped at shutdown` warnings beyond what you expect, and `mcp_background_jobs_total` keeps counting on the new replicas.

**Roll back:** redeploy the previous image tag (version tags such as `0.11.1` are the stable choice) (**Actions → Deploy** with that tag, or on the VM: `deploy/vm/deploy.sh <previous-tag>`, [decision 0009](decisions/0009-docker-vm-rolling-deploy.md)). Tool schemas are backward compatible within a minor version (see [versioning.md](versioning.md)), so rolling back one minor version is safe.

**Restart:** rolling restart. Uvicorn drains in-flight requests for up to 20 s on SIGTERM.

**Redis outage:** rate limits fall back to per-instance limits automatically, and a warning is logged (`redis rate limiter unavailable`). Service continues.

## If exposure widens: WAF or gateway
Needed before the server is reachable from outside the private network ([decision 0006](decisions/0006-phase3-scope.md)):
- Put a WAF or API gateway in front of nginx with bot filtering and per-IP rate limits as an outer layer
- Allow only `POST /mcp` from outside; block `/metrics`, `/healthz`, `/readyz` at the edge
- Cap body size at the edge (1 MB) and drop requests without `Content-Type: application/json`
- Add the gateway's IPs to `MCP_TRUSTED_PROXIES` so client IPs are seen correctly
- Re-review the [threat model](threat-model.md) and plan authentication (roadmap Phase 4)

## Model evals
Run before each minor or major release, and after any change to a tool description or schema. A run calls the Claude API 16 times and costs money.
```
.venv/bin/python evals/run_evals.py --dry-run     # free: validates cases against the live tool schemas
.venv/bin/python evals/run_evals.py               # paid: needs ANTHROPIC_API_KEY or `ant auth login`
```
Pass threshold: 90%. Results are saved to `evals/results/<version>-<timestamp>.json`.

| Date | Server version | Model | Pass rate | Notes |
|---|---|---|---|---|
| _not run yet_ | 0.4.0 | claude-opus-5-5 | – | Awaiting approval to run (paid) |

## Load testing
Target: 2× peak (~340 req/s) before each major release.
```
docker compose -f deploy/docker-compose.yml up --build
.venv/bin/locust -f loadtest/locustfile.py --host http://localhost:8080 \
    --users 400 --spawn-rate 50 --run-time 10m --headless --csv loadtest/results
```
Pass criteria: p95 < 500 ms, error rate < 1%, no instance restarts.

| Date | Setup | Throughput | p95 | Errors | Result |
|---|---|---|---|---|---|
| 2026-11-29 | 1 instance, laptop, no Redis, 200 users | ~200 req/s | 25 ms | 0.25% (`503` at the concurrency limit during ramp-up) | Partial: below the 340 req/s target, limited by the single load generator. Full run on the compose stack still to do. |
| 2026-11-29 | Compose stack: 2 instances + Redis + nginx, 400 users, 60 s, 4 Locust processes | 378 req/s | 4 ms (p99 34 ms) | 0% | **Pass.** Load split 11,346 / 11,395. Shared Redis limit confirmed: 130 requests from one client → 102 × 200, 28 × 429. |

## Update dependencies (lock files)
Dependencies are pinned with hashes (threat T10). After changing `pyproject.toml`, or to take updates, regenerate both lock files inside the base image so the pins match production:

```sh
docker run --rm -v "$PWD":/src -w /src python:3.13-slim sh -c "pip install -q pip-tools && \
  pip-compile -q --generate-hashes --allow-unsafe --strip-extras -o requirements.lock.txt pyproject.toml && \
  pip-compile -q --generate-hashes --allow-unsafe --strip-extras --extra dev -c requirements.lock.txt -o requirements-dev.lock.txt pyproject.toml"
```

Add `--upgrade` (or `--upgrade-package <name>`) to take newer versions. CI fails if `requirements.lock.txt` doesn't match `pyproject.toml`. Before merging a Dependabot PR, read the dependency's changelog: hashes stop tampering with a known release, not a malicious new one.
