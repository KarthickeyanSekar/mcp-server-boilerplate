#!/usr/bin/env bash
# Rolling deploy on a single Docker VM (decision 0009). Zero downtime: start new replicas
# beside the old ones, wait until they are healthy (nginx re-resolves DNS and adds them),
# then remove the old ones. Rollback = run again with the previous tag.
#
#   deploy/vm/deploy.sh <image-tag>          e.g. deploy/vm/deploy.sh 3f2c1ab
#
# Env: MCP_IMAGE_REPO (default ghcr.io/karthickeyansekar/mcp-server), MCP_REPLICAS (default 2),
#      MCP_PROFILES (default ""; compose profiles to enable),
#      HEALTH_TIMEOUT_S (default 90).
set -euo pipefail

TAG="${1:?usage: deploy.sh <image-tag>}"
REPO="${MCP_IMAGE_REPO:-ghcr.io/karthickeyansekar/mcp-server}"
REPLICAS="${MCP_REPLICAS:-2}"
TIMEOUT="${HEALTH_TIMEOUT_S:-90}"
cd "$(dirname "$0")/.."   # the deploy/ directory

export MCP_IMAGE="$REPO:$TAG"
profiles=()
for p in ${MCP_PROFILES-}; do profiles+=(--profile "$p"); done
dc() { docker compose -f docker-compose.yml -f vm/docker-compose.vm.yml ${profiles[@]+"${profiles[@]}"} "$@"; }

log() { echo "[deploy $(date -u +%H:%M:%S)] $*"; }

log "pulling $MCP_IMAGE"
docker pull -q "$MCP_IMAGE" >/dev/null 2>&1 || docker image inspect "$MCP_IMAGE" >/dev/null \
  || { log "image $MCP_IMAGE not found"; exit 1; }

old=$(dc ps -q mcp || true)
if [ -z "$old" ]; then
  log "first deploy: starting the stack"
  dc up -d --no-build --scale mcp="$REPLICAS"
else
  log "starting $REPLICAS new replicas beside $(echo "$old" | wc -l | tr -d ' ') old"
  dc up -d --no-build --no-recreate --scale mcp=$(( $(echo "$old" | wc -l) + REPLICAS )) mcp
fi

new=$(dc ps -q mcp | grep -vxF -f <(echo "${old:-none}") || true)
[ -n "$new" ] || { log "no new containers started"; exit 1; }

log "waiting up to ${TIMEOUT}s for new replicas to be healthy"
deadline=$(( SECONDS + TIMEOUT ))
for c in $new; do
  until [ "$(docker inspect -f '{{.State.Health.Status}}' "$c")" = healthy ]; do
    if [ "$(docker inspect -f '{{.State.Status}}' "$c")" != running ] || [ $SECONDS -ge $deadline ]; then
      log "new replica $c failed health checks; rolling back (removing new, keeping old)"
      docker logs --tail 30 "$c" || true
      echo "$new" | xargs docker rm -f >/dev/null
      exit 1
    fi
    sleep 2
  done
done

if [ -n "$old" ]; then
  log "new replicas healthy; letting nginx pick them up"
  sleep 12   # nginx re-resolves every 10 s (resolver valid=10s)
  # Take old replicas out of DNS first, so nginx stops sending them new requests; nginx
  # does not retry a POST that failed mid-flight. Then stop them once in-flight work drains.
  log "draining old replicas: removing them from DNS"
  net=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' $(echo "$old" | head -1))
  for c in $old; do for n in $net; do docker network disconnect "$n" "$c" 2>/dev/null || true; done; done
  # Graceful reload: new nginx workers re-resolve and open fresh upstream connections;
  # old workers finish their in-flight requests, and their idle keepalive connections to
  # the old replicas close with them instead of being reused into a dead network path.
  dc exec -T nginx nginx -s reload
  sleep 5
  log "stopping old replicas (SIGTERM drains in-flight requests for up to 20 s)"
  echo "$old" | xargs docker stop -t 25 >/dev/null
  echo "$old" | xargs docker rm >/dev/null
fi

# Bring the rest of the stack (nginx, redis) to the current config.
dc up -d --no-build --no-recreate --scale mcp="$REPLICAS"
log "deployed $MCP_IMAGE"
log "monitoring is separate: add this host to deploy/observability/targets/ on the monitoring host"
dc ps --format '{{.Name}} {{.Image}} {{.Status}}'
