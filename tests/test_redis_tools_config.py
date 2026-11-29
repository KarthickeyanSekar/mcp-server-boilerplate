import pytest

from mcp_server.config import RedisToolsSettings, Settings

ENV = ("MCP_REDIS_TOOLS_ENABLED", "MCP_REDIS_URL", "MCP_REDIS_TOOLS_URL", "MCP_REDIS_TOOLS_MODE",
       "MCP_REDIS_TOOLS_KEY_PREFIX", "MCP_REDIS_TOOLS_MAX_RESULTS")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)


def test_defaults_are_local_and_read_only():
    cfg = RedisToolsSettings()
    assert cfg.url == "redis://localhost:6379/0"
    assert cfg.mode == "readonly" and cfg.read_only
    assert cfg.key_prefix == ""
    assert cfg.max_results == 100


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("MCP_REDIS_TOOLS_URL", "rediss://:pw@cache.internal:6380/2")
    monkeypatch.setenv("MCP_REDIS_TOOLS_MODE", " ReadOnly ")
    monkeypatch.setenv("MCP_REDIS_TOOLS_KEY_PREFIX", "myapp:")
    monkeypatch.setenv("MCP_REDIS_TOOLS_MAX_RESULTS", "25")
    cfg = RedisToolsSettings()
    assert cfg.url.startswith("rediss://") and cfg.mode == "readonly"
    assert cfg.key_prefix == "myapp:" and cfg.max_results == 25


@pytest.mark.parametrize("name,value,message", [
    ("MCP_REDIS_TOOLS_MODE", "readwrite", "Phase 4"),
    ("MCP_REDIS_TOOLS_MODE", "admin", "must be one of"),
    ("MCP_REDIS_TOOLS_URL", "http://localhost:6379", "redis://"),
    ("MCP_REDIS_TOOLS_MAX_RESULTS", "0", "at least 1"),
    ("MCP_REDIS_TOOLS_KEY_PREFIX", "app:*", "glob"),
])
def test_invalid_values_fail_at_startup(monkeypatch, name, value, message):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=message):
        RedisToolsSettings()


@pytest.mark.parametrize("limits,tools", [
    ("redis://localhost:6379/0", "redis://localhost:6379/0"),
    ("redis://127.0.0.1:6379", "redis://localhost/0"),
    ("redis://:secret@REDIS:6379/1", "rediss://redis:6379/1"),
])
def test_refuses_to_share_the_rate_limit_store(monkeypatch, limits, tools):
    monkeypatch.setenv("MCP_REDIS_TOOLS_ENABLED", "true")
    monkeypatch.setenv("MCP_REDIS_URL", limits)
    monkeypatch.setenv("MCP_REDIS_TOOLS_URL", tools)
    with pytest.raises(ValueError, match="rate-limit store"):
        Settings()


def test_separate_database_on_same_host_is_allowed(monkeypatch):
    monkeypatch.setenv("MCP_REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("MCP_REDIS_TOOLS_URL", "redis://redis:6379/1")
    assert Settings().redis_tools.url.endswith("/1")


def test_version_defaults_to_package_and_can_be_overridden(monkeypatch):
    from mcp_server import __version__
    monkeypatch.delenv("MCP_SERVICE_VERSION", raising=False)
    assert Settings().service_version == __version__
    monkeypatch.setenv("MCP_SERVICE_VERSION", "0.5.0-rc.1")
    monkeypatch.setenv("MCP_BUILD_ID", "abc1234")
    s = Settings()
    assert (s.service_version, s.build_id) == ("0.5.0-rc.1", "abc1234")


def test_invalid_version_fails_at_startup(monkeypatch):
    monkeypatch.setenv("MCP_SERVICE_VERSION", "latest")
    with pytest.raises(ValueError, match="semantic version"):
        Settings()


def test_healthz_reports_version(monkeypatch):
    from starlette.testclient import TestClient

    from mcp_server.bootstrap import build_app
    monkeypatch.setenv("MCP_SERVICE_VERSION", "9.9.9")
    monkeypatch.setenv("MCP_BUILD_ID", "deadbee")
    with TestClient(build_app(Settings())) as client:
        assert client.get("/healthz").json() == {"status": "ok", "version": "9.9.9", "build": "deadbee"}
