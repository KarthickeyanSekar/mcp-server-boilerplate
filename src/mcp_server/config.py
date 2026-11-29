"""Settings loaded from environment variables. No secrets live in code."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from . import __version__

_SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")

REDIS_TOOLS_MODES = ("readonly", "readwrite")
# Decision 0012: readwrite is available now that auth exists, and only with auth on.
REDIS_TOOLS_WRITES_ALLOWED = True


def _list(name: str, default: str) -> list[str]:
    return [v.strip() for v in os.getenv(name, default).split(",") if v.strip()]


def _float_pairs(name: str, default: str) -> dict[str, float]:
    out = {}
    for item in _list(name, default):
        key, _, value = item.partition("=")
        try:
            out[key.strip()] = float(value)
        except ValueError:
            raise ValueError(f"{name}: '{item}' must look like tool_name=seconds, e.g. lookup_order=3") from None
    return out


def _pairs(name: str, default: str) -> dict[str, int]:
    out = {}
    for item in _list(name, default):
        key, _, value = item.partition("=")
        if key and value.isdigit():
            out[key.strip()] = int(value)
    return out


def _redis_target(url: str) -> tuple[str, int, int]:
    """(host, port, db) for comparing two Redis URLs; ignores credentials and TLS."""
    parts = urlsplit(url)
    host = (parts.hostname or "localhost").lower()
    if host in ("127.0.0.1", "::1"):
        host = "localhost"
    db_path = parts.path.lstrip("/")
    return host, parts.port or 6379, int(db_path) if db_path.isdigit() else 0


@dataclass(frozen=True)
class RedisToolsSettings:
    """Redis exposed to the model as tools (decision 0007). Separate from MCP_REDIS_URL."""

    # Opt-in: the server has no auth yet, so these tools would expose this Redis to the whole network.
    enabled: bool = field(default_factory=lambda: os.getenv("MCP_REDIS_TOOLS_ENABLED", "false").strip().lower() in ("1", "true", "yes"))
    url: str = field(default_factory=lambda: os.getenv("MCP_REDIS_TOOLS_URL", "redis://localhost:6379/0"))
    mode: str = field(default_factory=lambda: os.getenv("MCP_REDIS_TOOLS_MODE", "readonly").strip().lower())
    key_prefix: str = field(default_factory=lambda: os.getenv("MCP_REDIS_TOOLS_KEY_PREFIX", ""))
    max_results: int = field(default_factory=lambda: int(os.getenv("MCP_REDIS_TOOLS_MAX_RESULTS", "100")))
    # readwrite only (decision 0012): glob allow-list of writable keys, each under the prefix.
    write_patterns: list[str] = field(default_factory=lambda: _list("MCP_REDIS_TOOLS_WRITE_PATTERNS", ""))
    max_write_bytes: int = field(default_factory=lambda: int(os.getenv("MCP_REDIS_TOOLS_MAX_WRITE_BYTES", "65536")))
    # Signs write confirmations; the same value on every instance (a preview on one, apply on another).
    confirm_secret: str = field(default_factory=lambda: os.getenv("MCP_REDIS_TOOLS_CONFIRM_SECRET", ""), repr=False)

    def __post_init__(self) -> None:
        if urlsplit(self.url).scheme not in ("redis", "rediss"):
            raise ValueError("MCP_REDIS_TOOLS_URL must start with redis:// or rediss://, e.g. redis://localhost:6379/0")
        if self.mode not in REDIS_TOOLS_MODES:
            raise ValueError(f"MCP_REDIS_TOOLS_MODE must be one of {', '.join(REDIS_TOOLS_MODES)}; got {self.mode!r}")
        if self.mode == "readwrite" and not REDIS_TOOLS_WRITES_ALLOWED:
            raise ValueError("MCP_REDIS_TOOLS_MODE=readwrite is not available until authentication ships (Phase 4). Use readonly.")
        if set("*?[]\\") & set(self.key_prefix):
            raise ValueError("MCP_REDIS_TOOLS_KEY_PREFIX must not contain glob characters (* ? [ ] \\)")
        if self.max_results < 1:
            raise ValueError("MCP_REDIS_TOOLS_MAX_RESULTS must be at least 1")
        if self.enabled and self.mode == "readwrite":
            if not self.write_patterns:
                raise ValueError("MCP_REDIS_TOOLS_MODE=readwrite needs MCP_REDIS_TOOLS_WRITE_PATTERNS "
                                 "(glob allow-list of writable keys, e.g. 'app:cache:*')")
            outside = [p for p in self.write_patterns if not p.startswith(self.key_prefix)]
            if outside:
                raise ValueError(f"MCP_REDIS_TOOLS_WRITE_PATTERNS must start with the key prefix; got {outside}")
            if len(self.confirm_secret.encode()) < 32:
                raise ValueError("MCP_REDIS_TOOLS_MODE=readwrite needs MCP_REDIS_TOOLS_CONFIRM_SECRET "
                                 "(at least 32 random characters, the same on every instance)")
            if not 1 <= self.max_write_bytes <= 1048576:
                raise ValueError("MCP_REDIS_TOOLS_MAX_WRITE_BYTES must be between 1 and 1048576")

    @property
    def read_only(self) -> bool:
        return self.mode == "readonly"


AUTH_MODES = ("off", "optional", "required")


@dataclass(frozen=True)
class AuthSettings:
    """OAuth 2.1 resource server (decision 0011). `off` keeps today's no-auth behaviour."""

    # off: no auth. optional: tokens are verified when sent; anonymous callers keep
    # MCP_AUTH_ANONYMOUS_SCOPES (the migration window). required: every MCP request needs a token.
    mode: str = field(default_factory=lambda: os.getenv("MCP_AUTH_MODE", "off").strip().lower())
    # Authorization server: exact `iss` value, and where its signing keys are published.
    issuer: str = field(default_factory=lambda: os.getenv("MCP_AUTH_ISSUER", "").strip())
    jwks_url: str = field(default_factory=lambda: os.getenv("MCP_AUTH_JWKS_URL", "").strip())
    # This server's canonical URL, e.g. https://mcp.internal.example.com/mcp. Tokens must carry it
    # in `aud` (RFC 8707), and it is the `resource` in the protected resource metadata.
    resource_url: str = field(default_factory=lambda: os.getenv("MCP_AUTH_RESOURCE_URL", "").strip())
    algorithms: list[str] = field(default_factory=lambda: _list("MCP_AUTH_ALGORITHMS", "RS256,ES256"))
    # Scopes an anonymous caller gets in `optional` mode. Never includes redis:write.
    anonymous_scopes: list[str] = field(
        default_factory=lambda: _list("MCP_AUTH_ANONYMOUS_SCOPES", "catalog:read,redis:read"))

    def __post_init__(self) -> None:
        if self.mode not in AUTH_MODES:
            raise ValueError(f"MCP_AUTH_MODE must be one of {', '.join(AUTH_MODES)}; got {self.mode!r}")
        if self.mode != "off":
            missing = [n for n, v in (("MCP_AUTH_ISSUER", self.issuer), ("MCP_AUTH_JWKS_URL", self.jwks_url),
                                      ("MCP_AUTH_RESOURCE_URL", self.resource_url)) if not v]
            if missing:
                raise ValueError(f"MCP_AUTH_MODE={self.mode} needs {', '.join(missing)}")
            for name, url in (("MCP_AUTH_JWKS_URL", self.jwks_url), ("MCP_AUTH_ISSUER", self.issuer)):
                parts = urlsplit(url)
                if parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1"):
                    raise ValueError(f"{name} must use https (got {url!r})")

    @property
    def enabled(self) -> bool:
        return self.mode != "off"

    @property
    def metadata_url(self) -> str:
        """RFC 9728 well-known URL for resource_url: the path goes after the well-known prefix."""
        parts = urlsplit(self.resource_url)
        return f"{parts.scheme}://{parts.netloc}/.well-known/oauth-protected-resource{parts.path.rstrip('/')}"


@dataclass(frozen=True)
class Settings:
    # Reported in MCP serverInfo and /healthz. Defaults to pyproject.toml; CI may override (e.g. 0.5.0-rc.1).
    service_version: str = field(default_factory=lambda: os.getenv("MCP_SERVICE_VERSION", "").strip() or __version__)
    # Optional build identifier (git SHA, image digest), reported alongside the version.
    build_id: str = field(default_factory=lambda: os.getenv("MCP_BUILD_ID", "").strip())
    host: str = field(default_factory=lambda: os.getenv("MCP_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.getenv("MCP_PORT", "8000")))
    allowed_origins: list[str] = field(
        default_factory=lambda: _list("MCP_ALLOWED_ORIGINS", "http://localhost,http://127.0.0.1")
    )
    allowed_hosts: list[str] = field(
        default_factory=lambda: _list("MCP_ALLOWED_HOSTS", "localhost:*,127.0.0.1:*")
    )
    # Proxies whose X-Forwarded-For we trust (the load balancer). Empty = trust none.
    trusted_proxies: list[str] = field(default_factory=lambda: _list("MCP_TRUSTED_PROXIES", ""))
    max_body_bytes: int = field(default_factory=lambda: int(os.getenv("MCP_MAX_BODY_BYTES", "1048576")))
    global_rate_per_min: int = field(default_factory=lambda: int(os.getenv("MCP_GLOBAL_RATE_PER_MIN", "1500")))
    client_rate_per_min: int = field(default_factory=lambda: int(os.getenv("MCP_CLIENT_RATE_PER_MIN", "100")))
    max_output_chars: int = field(default_factory=lambda: int(os.getenv("MCP_MAX_OUTPUT_CHARS", "20000")))
    downstream_timeout_s: float = field(default_factory=lambda: float(os.getenv("MCP_DOWNSTREAM_TIMEOUT_S", "10")))
    redis_url: str = field(default_factory=lambda: os.getenv("MCP_REDIS_URL", ""))
    redis_tools: RedisToolsSettings = field(default_factory=RedisToolsSettings)
    auth: AuthSettings = field(default_factory=AuthSettings)
    max_concurrency: int = field(default_factory=lambda: int(os.getenv("MCP_MAX_CONCURRENCY", "64")))
    # Phase 3: response cache for read-only tools (0 disables).
    cache_ttl_s: float = field(default_factory=lambda: float(os.getenv("MCP_CACHE_TTL_S", "30")))
    cache_max_entries: int = field(default_factory=lambda: int(os.getenv("MCP_CACHE_MAX_ENTRIES", "1000")))
    # Per-tool, per-client limits, e.g. "search_products=60,get_product=120". Unlisted tools: no extra limit.
    tool_rate_limits: dict[str, int] = field(default_factory=lambda: _pairs("MCP_TOOL_RATE_LIMITS", "search_products=60,get_product=120,find_products=60,get_find_result=120,get_job_result=120,cancel_find=30,describe_match=60,redis_set=20,redis_hset=20,redis_del=10"))
    # Same client + tool + arguments more than N times a minute = runaway agent loop.
    loop_max_repeats_per_min: int = field(default_factory=lambda: int(os.getenv("MCP_LOOP_MAX_REPEATS_PER_MIN", "10")))
    # Cap on downstream calls per UTC day (0 = no cap). Protects paid downstream APIs.
    downstream_daily_quota: int = field(default_factory=lambda: int(os.getenv("MCP_DOWNSTREAM_DAILY_QUOTA", "0")))
    # Voice-first find_products tool (spoken input, `speak` output, max 3 items).
    voice_tools_enabled: bool = field(default_factory=lambda: os.getenv("MCP_VOICE_TOOLS_ENABLED", "true").strip().lower() in ("1", "true", "yes"))
    # Longest find_products waits for the catalog before saying it's slow (silence breaks a voice call).
    voice_deadline_s: float = field(default_factory=lambda: float(os.getenv("MCP_VOICE_DEADLINE_S", "1.5")))
    # Voice follow-ups (decision 0013): how long results and slow-search jobs are kept, the longest a
    # background search may run, and how many may run at once on one instance.
    voice_result_ttl_s: float = field(default_factory=lambda: float(os.getenv("MCP_VOICE_RESULT_TTL_S", "300")))
    voice_job_timeout_s: float = field(default_factory=lambda: float(os.getenv("MCP_VOICE_JOB_TIMEOUT_S", "30")))
    voice_max_jobs: int = field(default_factory=lambda: int(os.getenv("MCP_VOICE_MAX_JOBS", "100")))
    # On SIGTERM, seconds to let background jobs finish before marking them failed. Keep below Uvicorn's
    # 20 s graceful shutdown and deploy.sh's `docker stop -t 25`.
    job_drain_s: float = field(default_factory=lambda: float(os.getenv("MCP_JOB_DRAIN_S", "15")))
    # Deadline per deferrable tool (decision 0014): past it the tool returns a job_id instead of
    # blocking. Tools not listed use MCP_VOICE_DEADLINE_S. e.g. "find_products=1.5,lookup_order=3".
    tool_deadlines: dict[str, float] = field(default_factory=lambda: _float_pairs("MCP_TOOL_DEADLINES", ""))
    # Optional HTTP catalog instead of the sample data (decision 0014). Empty = sample data.
    catalog_api_url: str = field(default_factory=lambda: os.getenv("MCP_CATALOG_API_URL", "").rstrip("/"))
    catalog_api_token_url: str = field(default_factory=lambda: os.getenv("MCP_CATALOG_API_TOKEN_URL", ""))
    catalog_api_client_id: str = field(default_factory=lambda: os.getenv("MCP_CATALOG_API_CLIENT_ID", ""))
    catalog_api_client_secret: str = field(default_factory=lambda: os.getenv("MCP_CATALOG_API_CLIENT_SECRET", ""),
                                           repr=False)
    log_level: str = field(default_factory=lambda: os.getenv("MCP_LOG_LEVEL", "INFO"))

    def _check_catalog_api(self) -> None:
        if not self.catalog_api_url:
            return
        local = (urlsplit(self.catalog_api_url).hostname or "") in ("localhost", "127.0.0.1")
        for name, url in (("MCP_CATALOG_API_URL", self.catalog_api_url),
                          ("MCP_CATALOG_API_TOKEN_URL", self.catalog_api_token_url)):
            if url and urlsplit(url).scheme != "https" and not local:
                raise ValueError(f"{name} must be https (credentials and catalog data travel over it)")
        oauth = (self.catalog_api_token_url, self.catalog_api_client_id, self.catalog_api_client_secret)
        if any(oauth) and not all(oauth):
            raise ValueError("Set all of MCP_CATALOG_API_TOKEN_URL, MCP_CATALOG_API_CLIENT_ID and "
                             "MCP_CATALOG_API_CLIENT_SECRET, or none of them")

    def __post_init__(self) -> None:
        for name, value in (("MCP_VOICE_DEADLINE_S", self.voice_deadline_s),
                            ("MCP_VOICE_RESULT_TTL_S", self.voice_result_ttl_s),
                            ("MCP_VOICE_JOB_TIMEOUT_S", self.voice_job_timeout_s),
                            ("MCP_VOICE_MAX_JOBS", self.voice_max_jobs),
                            ("MCP_JOB_DRAIN_S", self.job_drain_s)):
            if value <= 0:
                raise ValueError(f"{name} must be greater than 0; got {value}")
        for tool, seconds in self.tool_deadlines.items():
            if seconds <= 0:
                raise ValueError(f"MCP_TOOL_DEADLINES: {tool} must be greater than 0 seconds; got {seconds}")
        self._check_catalog_api()
        if not _SEMVER.match(self.service_version):
            raise ValueError(f"MCP_SERVICE_VERSION must be a semantic version like 1.2.3; got {self.service_version!r}")
        # The model must never see the rate-limit store (decision 0007).
        if self.redis_tools.enabled and self.redis_url and _redis_target(self.redis_url) == _redis_target(self.redis_tools.url):
            raise ValueError(
                "MCP_REDIS_TOOLS_URL points at the same Redis database as MCP_REDIS_URL (the rate-limit store). "
                "Use a different Redis or database number."
            )
        # Writes need an identity: anonymous callers never get redis:write (decision 0012).
        if self.redis_tools.enabled and self.redis_tools.mode == "readwrite" and not self.auth.enabled:
            raise ValueError("MCP_REDIS_TOOLS_MODE=readwrite needs authentication: set MCP_AUTH_MODE to "
                             "optional or required (decision 0012)")
