#!/usr/bin/env python3
"""Machine-readable threat model (OWASP pytm) for the Product Catalog MCP Server.

Mirrors section 9 (9.1-9.3) of docs/software-design-document.md. Keep both in sync.
Usage: see docs/threat-modeling/README.md.
"""

from pytm import TM, Actor, Boundary, Classification, Data, Dataflow, Datastore, ExternalEntity, Process, Server

tm = TM("Product Catalog MCP Server")
tm.description = (
    "Read-only MCP server exposing product catalog tools (and opt-in read-only Redis tools) "
    "to AI agents over stateless Streamable HTTP. Internal network only, no authentication until Phase 4."
)
tm.isOrdered = True
tm.mergeResponses = True
tm.assumptions = [
    "Reachable only from the internal network (ADR 0001).",
    "No authentication or authorization until Phase 4.",
    "All tools are read-only; Redis readwrite mode is refused at startup.",
    "Redis tools are off by default (MCP_REDIS_TOOLS_ENABLED=false).",
]

# Trust boundaries (SDD §9.2)
tb1 = Boundary("TB1 Internal network")
tb2 = Boundary("TB2 Container network")
tb3 = Boundary("TB3 Developer data")
tb4 = Boundary("TB4 Platform services")
tb5 = Boundary("TB5 Supply chain")

# Data
mcp_request = Data("MCP JSON-RPC request (tool name, arguments, headers)", classification=Classification.RESTRICTED)
catalog_result = Data("Catalog tool results", classification=Classification.RESTRICTED)
redis_data = Data("Redis tools target values", classification=Classification.SENSITIVE)
rate_counters = Data("Rate-limit counters", classification=Classification.RESTRICTED)
metrics = Data("Prometheus metrics", classification=Classification.RESTRICTED)
spans = Data("Trace spans (no argument values)", classification=Classification.RESTRICTED)
logs = Data("Redacted JSON logs", classification=Classification.RESTRICTED)
secrets = Data("Env secrets (Redis URLs, quotas)", classification=Classification.SECRET)
packages = Data("Dependencies and base image", classification=Classification.PUBLIC)

# Components (SDD §9.1)
client = Actor("C1 MCP client / agent")
client.inBoundary = tb1

edge = Server("C2 nginx edge")
edge.inBoundary = tb2
edge.OS = "Alpine Linux"
edge.isHardened = True
edge.sanitizesInput = False
edge.hasAccessControl = False
edge.implementsAuthenticationScheme = False

mcp = Process("C3 MCP server")
mcp.inBoundary = tb2
mcp.implementsAuthenticationScheme = False
mcp.authorizesSource = False
mcp.validatesInput = True
mcp.sanitizesInput = True
mcp.checksInputBounds = True
mcp.handlesResourceConsumption = True  # rate limits, loop detection, concurrency cap, quota
mcp.handlesCrashes = True
mcp.isHardened = True  # non-root, read-only root FS
mcp.hasAccessControl = False
mcp.encodesOutput = True

catalog = Datastore("C4 Catalog repository")
catalog.inBoundary = tb2
catalog.isSQL = False
catalog.storesSensitiveData = False

ratelimit_redis = Datastore("C5 Rate-limit Redis")
ratelimit_redis.inBoundary = tb2
ratelimit_redis.isSQL = False
ratelimit_redis.hasWriteAccess = True
ratelimit_redis.isEncrypted = False

tools_redis = Datastore("C6 Redis tools target (opt-in)")
tools_redis.inBoundary = tb3
tools_redis.isSQL = False
tools_redis.storesSensitiveData = True
tools_redis.hasWriteAccess = False
tools_redis.isEncrypted = False

prometheus = Process("C7 Prometheus")
prometheus.inBoundary = tb2

grafana = Process("C8 Grafana")
grafana.inBoundary = tb2
grafana.implementsAuthenticationScheme = True  # login required (T17), loopback-bound

otlp = ExternalEntity("C9 OTLP collector")
otlp.inBoundary = tb4

log_sink = Datastore("C10 Log sink")
log_sink.inBoundary = tb4
log_sink.storesLogData = True

secret_mgr = ExternalEntity("C11 Secret manager")
secret_mgr.inBoundary = tb4

ci = Process("C12 GitHub Actions CI")
ci.inBoundary = tb5

registry = ExternalEntity("C13 PyPI, Docker Hub, GHCR")
registry.inBoundary = tb5

# Data flows (SDD §9.3)
df1 = Dataflow(client, edge, "DF1 MCP request")
df1.protocol = "HTTPS (JSON-RPC 2.0)"
df1.dstPort = 8080
df1.data = mcp_request
df1.isEncrypted = True  # TLS at ingress
df1.authenticatesSource = False

df2 = Dataflow(edge, client, "DF2 MCP response")
df2.protocol = "HTTPS (JSON / SSE)"
df2.data = [catalog_result, redis_data]
df2.isResponse = True
df2.responseTo = df1

df3 = Dataflow(edge, mcp, "DF3 Proxied request")
df3.protocol = "HTTP/1.1"
df3.dstPort = 8000
df3.data = mcp_request
df3.isEncrypted = False

df4 = Dataflow(mcp, catalog, "DF4 Catalog query")
df4.protocol = "in-process"
df4.data = catalog_result

df5 = Dataflow(mcp, ratelimit_redis, "DF5 Rate-limit check")
df5.protocol = "Redis"
df5.dstPort = 6379
df5.data = rate_counters
df5.isEncrypted = False

df6 = Dataflow(mcp, tools_redis, "DF6 Redis read commands")
df6.protocol = "Redis (redis:// or rediss://)"
df6.dstPort = 6379
df6.data = redis_data
df6.isEncrypted = False  # rediss:// optional

df7 = Dataflow(prometheus, mcp, "DF7 Scrape /metrics")
df7.protocol = "HTTP"
df7.dstPort = 8000
df7.data = metrics

df8 = Dataflow(mcp, otlp, "DF8 Export spans")
df8.protocol = "OTLP/HTTP"
df8.data = spans

df9 = Dataflow(mcp, log_sink, "DF9 Write logs")
df9.protocol = "stdout"
df9.data = logs

df10 = Dataflow(secret_mgr, mcp, "DF10 Inject secrets")
df10.protocol = "environment variables"
df10.data = secrets

df11 = Dataflow(registry, ci, "DF11 Fetch pinned dependencies")
df11.protocol = "HTTPS"
df11.data = packages
df11.isEncrypted = True

df12 = Dataflow(grafana, prometheus, "DF12 PromQL queries")
df12.protocol = "HTTP"
df12.dstPort = 9090
df12.data = metrics

if __name__ == "__main__":
    tm.process()
