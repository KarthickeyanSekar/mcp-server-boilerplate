#!/usr/bin/env python3
"""Machine-readable threat model (OWASP pytm) for the Product Catalog MCP Server.

Mirrors section 9 (9.1-9.3) of docs/software-design-document.md. Keep both in sync.
Usage: see docs/threat-modeling/README.md.
"""

from pytm import TM, Actor, Boundary, Classification, Data, Dataflow, Datastore, ExternalEntity, Process, Server

tm = TM("Product Catalog MCP Server")
tm.description = (
    "MCP server exposing product catalog tools (and opt-in Redis tools: read-only by default, guarded "
    "single-key writes with auth) to AI agents over stateless Streamable HTTP. Internal network only. "
    "OAuth 2.1 resource server (JWT + scopes), staged off -> optional -> required."
)
tm.isOrdered = True
tm.mergeResponses = True
tm.assumptions = [
    "Reachable only from the internal network (ADR 0001).",
    "MCP_AUTH_MODE defaults to off; deployments move to optional, then required (ADR 0011).",
    "Tokens are short-lived JWTs from a trusted IdP, audience-bound to this server.",
    "Only redis_set, redis_hset, redis_del write; they need readwrite mode, auth, redis:write, "
    "an allow-listed key and a signed confirmation from a dry run (ADR 0012).",
    "Every tool is read-only or idempotent, because nginx retries POSTs.",
    "Redis tools are off by default (MCP_REDIS_TOOLS_ENABLED=false).",
    "Voice jobs and results live in C5 for at most MCP_VOICE_RESULT_TTL_S and are bound to the caller (ADR 0013).",
    "Third-party HTTP APIs are called only through DownstreamHttpClient, over https (ADR 0014).",
]

# Trust boundaries (SDD §9.2)
tb1 = Boundary("TB1 Internal network")
tb2 = Boundary("TB2 Container network")
tb3 = Boundary("TB3 Developer data")
tb4 = Boundary("TB4 Platform services")
tb5 = Boundary("TB5 Supply chain")
tb7 = Boundary("TB7 Identity provider")
tb8 = Boundary("TB8 Deployment")
tb9 = Boundary("TB9 Third-party APIs")

# Data
mcp_request = Data("MCP JSON-RPC request (tool name, arguments, headers)", classification=Classification.RESTRICTED)
catalog_result = Data("Catalog tool results", classification=Classification.RESTRICTED)
redis_data = Data("Redis tools target values", classification=Classification.SENSITIVE)
rate_counters = Data("Rate-limit counters", classification=Classification.RESTRICTED)
metrics = Data("Prometheus metrics", classification=Classification.RESTRICTED)
spans = Data("Trace spans (no argument values)", classification=Classification.RESTRICTED)
logs = Data("Redacted JSON logs", classification=Classification.RESTRICTED)
secrets = Data("Env secrets (Redis URLs, quotas)", classification=Classification.SECRET)
token = Data("OAuth access token (JWT)", classification=Classification.SECRET)
jwks = Data("Issuer public signing keys (JWKS)", classification=Classification.PUBLIC)
audit = Data("Audit records (subject, client, target, status)", classification=Classification.SENSITIVE)
deploy_bundle = Data("Deploy files, image tag, short-lived pull token", classification=Classification.SECRET)
packages = Data("Dependencies and base image", classification=Classification.PUBLIC)
voice_state = Data("Voice jobs and results (owner, SKUs, parsed search words, spoken answer)",
                   classification=Classification.RESTRICTED)
downstream_call = Data("Downstream API request and response (query, catalog data)",
                       classification=Classification.RESTRICTED)
downstream_token = Data("Downstream OAuth client secret and access token", classification=Classification.SECRET)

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
mcp.implementsAuthenticationScheme = True  # JWT validation when MCP_AUTH_MODE != off
mcp.authorizesSource = True  # scope per request
mcp.authenticatesDestination = False
mcp.validatesInput = True
mcp.sanitizesInput = True
mcp.checksInputBounds = True
mcp.handlesResourceConsumption = True  # rate limits, loop detection, concurrency cap, quota
mcp.handlesCrashes = True
mcp.isHardened = True  # non-root, read-only root FS
mcp.hasAccessControl = True  # scopes; redis:write never anonymous
mcp.encodesOutput = True

catalog = Datastore("C4 Catalog repository")
catalog.inBoundary = tb2
catalog.isSQL = False
catalog.storesSensitiveData = False

ratelimit_redis = Datastore("C5 Rate-limit and voice-state Redis")
ratelimit_redis.inBoundary = tb2
ratelimit_redis.isSQL = False
ratelimit_redis.hasWriteAccess = True
ratelimit_redis.isEncrypted = False
ratelimit_redis.storesSensitiveData = False  # counters, plus voice state that expires in minutes (ADR 0013)

tools_redis = Datastore("C6 Redis tools target (opt-in)")
tools_redis.inBoundary = tb3
tools_redis.isSQL = False
tools_redis.storesSensitiveData = True
tools_redis.hasWriteAccess = True  # readwrite mode only: SET/HSET/DEL, one allow-listed key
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

idp = ExternalEntity("C15 OAuth authorization server (IdP)")
idp.inBoundary = tb7

audit_store = Datastore("C16 Audit log store")
audit_store.inBoundary = tb4
audit_store.storesLogData = True
audit_store.storesSensitiveData = True  # subject may identify a person

vm = Server("C17 Docker VM")
vm.inBoundary = tb8
vm.isHardened = True

third_party = ExternalEntity("C18 Third-party API (opt-in, e.g. MCP_CATALOG_API_URL)")
third_party.inBoundary = tb9

# Data flows (SDD §9.3)
df1 = Dataflow(client, edge, "DF1 MCP request")
df1.protocol = "HTTPS (JSON-RPC 2.0)"
df1.dstPort = 8080
df1.data = mcp_request
df1.isEncrypted = True  # TLS at ingress
df1.authenticatesSource = True  # bearer token when auth is on (off by default)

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

df6 = Dataflow(mcp, tools_redis, "DF6 Redis reads and guarded writes")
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

df13 = Dataflow(client, idp, "DF13 OAuth authorization flow")
df13.protocol = "HTTPS (OAuth 2.1)"
df13.data = token
df13.isEncrypted = True

df14 = Dataflow(mcp, idp, "DF14 Fetch JWKS")
df14.protocol = "HTTPS"
df14.data = jwks
df14.isEncrypted = True

df15 = Dataflow(mcp, audit_store, "DF15 Write audit records")
df15.protocol = "log pipeline"
df15.data = audit

df16 = Dataflow(ci, vm, "DF16 Deploy over SSH")
df16.protocol = "SSH (pinned host key)"
df16.dstPort = 22
df16.data = deploy_bundle
df16.isEncrypted = True
df16.authenticatesSource = True

df18 = Dataflow(mcp, ratelimit_redis, "DF18 Voice jobs and results")
df18.protocol = "Redis"
df18.dstPort = 6379
df18.data = voice_state
df18.isEncrypted = False

df19 = Dataflow(mcp, third_party, "DF19 Downstream API calls")
df19.protocol = "HTTPS (DownstreamHttpClient)"
df19.dstPort = 443
df19.data = downstream_call
df19.isEncrypted = True
df19.authenticatesDestination = True

df20 = Dataflow(mcp, third_party, "DF20 Downstream OAuth client credentials")
df20.protocol = "HTTPS (OAuth 2.0 client credentials)"
df20.dstPort = 443
df20.data = downstream_token
df20.isEncrypted = True

if __name__ == "__main__":
    tm.process()
