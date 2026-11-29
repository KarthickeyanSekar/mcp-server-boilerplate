"""Enforce the dependency rule: inner layers never import outer layers or frameworks."""

import ast
import pathlib

import pytest

SRC = pathlib.Path(__file__).parent.parent / "src" / "mcp_server"

FORBIDDEN = {
    "domain": {"mcp", "starlette", "pydantic", "redis", "prometheus_client", "opentelemetry",
               "mcp_server.application", "mcp_server.infrastructure", "mcp_server.interface", "mcp_server.bootstrap"},
    "application": {"mcp", "starlette", "redis", "prometheus_client", "opentelemetry",
                    "mcp_server.infrastructure", "mcp_server.interface", "mcp_server.bootstrap"},
    "infrastructure": {"mcp", "starlette", "mcp_server.interface", "mcp_server.bootstrap", "mcp_server.application"},
    "interface": {"mcp_server.bootstrap", "redis"},
}


def _imports(path: pathlib.Path, layer: str):
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield a.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # resolve relative import to an absolute module name
                base = ["mcp_server", layer][: max(0, 2 - node.level + 1)]
                yield ".".join(base + ([node.module] if node.module else []))
            else:
                yield node.module or ""


@pytest.mark.parametrize("layer", sorted(FORBIDDEN))
def test_layer_dependencies(layer):
    bad = []
    for f in (SRC / layer).glob("*.py"):
        for mod in _imports(f, layer):
            if any(mod == x or mod.startswith(x + ".") for x in FORBIDDEN[layer]):
                bad.append(f"{f.name}: {mod}")
    assert not bad, f"{layer} breaks the dependency rule: {bad}"
