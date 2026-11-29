# VM deployment checklist

First deploy of the MCP server to a single Docker VM ([decision 0009](decisions/0009-docker-vm-rolling-deploy.md)). The VM runs the **published Docker image** from GHCR. Nothing is built on the VM, and it never needs the source code. Work through the sections in order and tick each box. Later deploys are automatic (section 5); day-to-day operations are in the [runbook](runbook.md).

Paths assume the default `VM_DIR=/opt/mcp-server`.

## 1. Before you start

- [ ] **A published image exists.** Every green `main` build is pushed as `ghcr.io/<owner>/mcp-server:<short-sha>` (and `:main`). Check the latest **CI** run on `main` has a green `publish` job, and note its short SHA from the job summary.
- [ ] **Exposure is decided.** The VM is on a private network only. Nothing in this stack is meant for the internet ([decision 0001](decisions/0001-exposure-and-auth.md)).
- [ ] **Auth mode is decided.** `MCP_AUTH_MODE=off` (the default) is acceptable while the server is internal. To start the migration, use `optional` and set the issuer, JWKS and resource URL ([decision 0011](decisions/0011-oauth-resource-server.md)).
- [ ] **Redis tools are decided.** Leave `MCP_REDIS_TOOLS_ENABLED=false` unless everyone who can reach the VM may read that Redis (threat T13). Write mode needs auth and a confirm secret ([decision 0012](decisions/0012-guarded-redis-writes.md)).
- [ ] **Someone owns the alerts.** Otherwise they fire into nothing.

## 2. Prepare the VM

- [ ] Linux VM on the private network, with at least 2 vCPU and 2 GB RAM for 2 replicas, Redis, nginx and the monitoring stack.
- [ ] Docker Engine and the Compose plugin installed: `docker compose version` reports v2.
- [ ] A deploy user (e.g. `deploy`) in the `docker` group, with an SSH key that is used only for deploys:
  ```bash
  sudo adduser --disabled-password deploy && sudo usermod -aG docker deploy
  # on your machine: ssh-keygen -t ed25519 -f mcp-deploy -C mcp-deploy  →  add mcp-deploy.pub to ~deploy/.ssh/authorized_keys
  ```
- [ ] `sudo mkdir -p /opt/mcp-server && sudo chown deploy: /opt/mcp-server`
- [ ] **Firewall:** port **8080** (nginx, the MCP endpoint) open only to the client network. Port **22** open to wherever the deploy runs from (GitHub-hosted runners use changing IPs, so allow them, use a self-hosted runner, or go through a bastion). Ports 3000 and 9090 are bound to `127.0.0.1` already; reach them over an SSH tunnel.

## 3. Configure the server (`/opt/mcp-server/.env`)

Compose loads `.env` from **`/opt/mcp-server/.env`**, the folder above `deploy/`. A file anywhere else is silently ignored. The Deploy workflow never touches it.

- [ ] `cp` the keys you need from [.env.example](../.env.example) and set at least:

  | Setting | Value | Why |
  |---|---|---|
  | `MCP_BUILD_ID` | leave empty | The image already carries its commit |
  | `MCP_ALLOWED_ORIGINS` | the origins of any browser-based clients | Requests without an `Origin` (most MCP clients) are allowed anyway |
  | `MCP_DOWNSTREAM_DAILY_QUOTA` | a cap, before any paid API is connected | Cost limit |
  | `MCP_AUTH_*` | per section 1 | |
  | `OTEL_EXPORTER_OTLP_ENDPOINT` | your collector, if any | Traces |
  | `OTEL_SERVICE_NAME` | e.g. `catalog-mcp` | Distinguishes this server in traces |

- [ ] **Don't set these; compose sets them and its values win over `.env`:** `MCP_HOST`, `MCP_REDIS_URL`, `MCP_ALLOWED_HOSTS` (nginx rewrites `Host`, so clients can use any hostname), `MCP_TRUSTED_PROXIES` (nginx's fixed IP).
- [ ] `chmod 600 /opt/mcp-server/.env`. It may hold secrets; never commit it.

## 4. First deploy

- [ ] **GitHub → Settings → Environments → `production`**, add the secrets:

  | Secret | Value |
  |---|---|
  | `VM_HOST` | VM address |
  | `VM_USER` | `deploy` |
  | `VM_SSH_KEY` | contents of the private key `mcp-deploy` |
  | `VM_KNOWN_HOSTS` | output of `ssh-keyscan <VM_HOST>`, checked against the VM's real fingerprint (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the VM) |
  | `VM_DIR` | only if not `/opt/mcp-server` |

- [ ] Optional: add **required reviewers** on the environment so every deploy waits for approval.
- [ ] **Actions → Deploy → Run workflow** with the short SHA from section 1. The workflow copies `deploy/` to the VM, logs in to GHCR with a short-lived token, runs `deploy/vm/deploy.sh <tag>` and logs out.
- [ ] The run ends with `deployed ghcr.io/<owner>/mcp-server:<tag>`, and the container list shows 2 `mcp` replicas as `healthy`.

## 5. Verify

On the VM:
- [ ] `curl -s localhost:8080/healthz` returns `{"status": "ok", …, "build": "<tag>"}` with the tag you deployed.
- [ ] `curl -s localhost:8080/readyz` returns 200.
- [ ] `curl -s -o /dev/null -w '%{http_code}\n' localhost:8080/metrics` returns **403** (metrics are internal, threat T16).
- [ ] `docker compose -f /opt/mcp-server/deploy/docker-compose.yml ps` shows `redis`, `redis-exporter`, `nginx` and 2× `mcp`, all running.

From a client machine:
- [ ] An MCP client (or Postman, see the README) connects to `http://<VM_HOST>:8080/mcp`, lists the tools and gets a result from `search_products`.
- [ ] With `MCP_AUTH_MODE=optional` or `required`: a request without a token gets the expected result (open, or 401 with `WWW-Authenticate`), and one with a valid token works.

Zero-downtime check (optional, recommended once):
- [ ] Run **Deploy** again with the same tag while sending steady traffic (e.g. a `curl` loop on `/healthz`). Expect no failed requests ([decision 0009](decisions/0009-docker-vm-rolling-deploy.md) measured 1 in 1,370 under back-to-back rollouts).

## 6. Monitoring

The replicas and `redis-exporter` don't publish ports outside Docker, so Prometheus has to run **on this VM**, joined to the server's Docker network ([decision 0010](decisions/0010-shared-observability-stack.md)). A Prometheus on another host can't reach them yet.

- [ ] Copy `deploy/observability/` to the VM (e.g. `/opt/mcp-observability/`). The Deploy workflow doesn't ship it.
- [ ] `cp .env.example .env` there and set a long `GF_ADMIN_PASSWORD` (`openssl rand -base64 24`), then `chmod 600 .env`.
- [ ] Start it with the override that joins the server network:
  ```bash
  docker compose -f docker-compose.yml -f docker-compose.local.yml up -d
  ```
  The `mcp-local` and `redis-local` jobs find the replicas and the exporter automatically and label them `service=local`.
- [ ] Open a tunnel: `ssh -L 3000:localhost:3000 -L 9090:localhost:9090 deploy@<VM_HOST>`.
- [ ] Prometheus → **Status → Targets**: 2× `mcp-local` and 1× `redis-local`, all **UP**.
- [ ] Grafana (http://localhost:3000, log in as admin) → **MCP server: traffic** shows the requests from section 5.
- [ ] **Alert test:** `docker compose -f /opt/mcp-server/deploy/docker-compose.yml stop redis`. Within about 3 minutes, `MCPRateLimitRedisDown` fires in Prometheus → **Alerts**, and the server keeps answering `/healthz`. Then `start redis` and check the alert clears.
- [ ] Decide where alerts go. Prometheus here has no Alertmanager, so alerts are only visible in its UI until one is added.

## 7. Rollback and day 2

- [ ] **Rollback rehearsed:** **Actions → Deploy** with the previous tag. On the VM, the fallback is `MCP_IMAGE_REPO=ghcr.io/<owner>/mcp-server /opt/mcp-server/deploy/vm/deploy.sh <previous-tag>` after `docker login ghcr.io` with a token that has `read:packages`.
- [ ] **Automatic deploys:** from now on, every green `main` build deploys itself (gated by the environment reviewers, if set).
- [ ] **Disk:** container logs rotate at 20 MB × 5. Old images aren't pruned; add a weekly `docker image prune -af --filter until=168h`.
- [ ] **SLO clock:** the 2 weeks of production SLOs (roadmap Phase 2 exit) start from this deploy.
- [ ] Record the VM, the first deployed tag and the date in the release notes or the ops log.
