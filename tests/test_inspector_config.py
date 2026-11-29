"""mcp-inspector.json stays in step with the server's defaults and protocol era (README, decision 0005)."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from mcp_server.config import Settings
from tests.test_interface import PROTOCOL

CONFIG = json.loads((Path(__file__).parent.parent / "mcp-inspector.json").read_text())


def test_local_entry_matches_default_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_HOST", raising=False)
    monkeypatch.delenv("MCP_PORT", raising=False)
    settings = Settings()
    url = urlsplit(CONFIG["mcpServers"]["local"]["url"])
    assert (url.hostname, url.port, url.path) == (settings.host, settings.port, "/mcp")


@pytest.mark.parametrize("name", sorted(CONFIG["mcpServers"]))
def test_every_entry_uses_the_modern_era(name: str) -> None:
    # Inspector defaults to the legacy era; without this it silently tests the fallback path.
    entry = CONFIG["mcpServers"][name]
    assert entry["type"] == "streamable-http" and entry["protocolEra"] == "modern"
    assert PROTOCOL == "2026-07-28", "server moved to a new protocol: recheck Inspector's era names"


def test_config_holds_no_credentials() -> None:
    for entry in CONFIG["mcpServers"].values():
        assert not {"headers", "env", "oauth"} & entry.keys()
