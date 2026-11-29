# 0010: One shared observability stack for all MCP servers

**Status:** Accepted · 2026-11-29

## Context
Prometheus and Grafana shipped as an `observability` profile inside each server's compose stack (`deploy/docker-compose.yml`), and `deploy/vm/deploy.sh` turned it on by default. That works for one server. With many MCP servers (say 20), it means 20 Prometheus instances, 20 Grafanas, 20 copies of the alert rules, and no single view across the fleet.

## Decision
- Prometheus, Grafana, the alert rules and the dashboard live in `deploy/observability/`, a separate compose project (`mcp-observability`) deployed **once per fleet**.
- Server stacks (`deploy/docker-compose.yml`, `deploy/vm/`) run only the app, Redis and nginx.
- Prometheus finds servers with `file_sd_configs` over `targets/*.yml`, one file per server. Each target has a `service` label. Prometheus re-reads the files, so adding a server needs no restart.
- The dashboard has a `service` variable (multi-select, default All). Alerts aggregate `by (service)`, so one failing server isn't averaged away by healthy ones, and each alert names its server.
- A `mcp-local` job (compose DNS) plus `docker-compose.local.yml` keeps the one-laptop setup working.

## Consequences
- Prometheus must reach each server's port 8000 directly over a private network. **Not yet possible across hosts:** on the Docker VM ([decision 0009](0009-docker-vm-rolling-deploy.md)) the replicas and `redis-exporter` publish no ports, so for now Prometheus runs on the same VM, joined to its Docker network. Exposing a private-only metrics endpoint per VM is a follow-up. `/metrics` stays blocked at nginx; never expose it publicly to make scraping work (threat T16).
- Real target files hold private addresses, so `targets/*.yml` is git-ignored; only `servers.yml.example` is committed.
- Upgrading Grafana or the dashboard is one deploy, not one per server.
- The `observability` compose profile is gone. Anyone using `--profile observability` must switch to the separate stack (see the runbook).
- Each server stack runs a `redis_exporter` for its rate-limit Redis; the shared Prometheus scrapes it from `targets/redis/`. The rate-limit Redis itself stays per stack: it is in the request path and its keys carry no server name.
- Traces: point every server's `OTEL_EXPORTER_OTLP_ENDPOINT` at one shared collector, for the same reasons.
