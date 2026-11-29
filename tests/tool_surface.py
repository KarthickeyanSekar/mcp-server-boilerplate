"""Test helper: capture, normalise and diff the public `tools/list` surface (decision 0015)."""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from typing import Any

SNAPSHOT_DIR = Path(__file__).parent / "snapshots"
# Keys the SDK or pydantic generate that say nothing about the contract; dropping them keeps
# snapshots stable across SDK upgrades.
_NOISE_KEYS = {"title"}
_AUTH = "auth"  # pseudo-key: configure auth through tests.test_auth instead of a raw env var
_SCHEMA_MAPS = {"properties", "$defs", "definitions", "patternProperties"}

# Keyword -> which direction counts as narrowing for an input (a value the client sends).
_LOWER_IS_NARROWER = {"maxLength", "maximum", "exclusiveMaximum", "maxItems", "maxProperties"}
_HIGHER_IS_NARROWER = {"minLength", "minimum", "exclusiveMinimum", "minItems", "minProperties"}


def surfaces() -> dict[str, Any]:
    """Named server configurations whose tool surface is snapshotted, as `name -> env overrides`."""
    return {
        "tools": {},
        "tools_redis": {"MCP_REDIS_TOOLS_ENABLED": "true", "MCP_REDIS_TOOLS_KEY_PREFIX": "app:"},
        # Write tools need auth (decision 0012); this surface is what an authenticated client lists.
        "tools_redis_readwrite": {"MCP_REDIS_TOOLS_ENABLED": "true", "MCP_REDIS_TOOLS_KEY_PREFIX": "app:",
                                  "MCP_REDIS_TOOLS_MODE": "readwrite", "MCP_REDIS_TOOLS_WRITE_PATTERNS": "app:cache:*",
                                  "MCP_REDIS_TOOLS_CONFIRM_SECRET": "s" * 40, _AUTH: "optional"},
    }


def capture(env: dict[str, str], monkeypatch: Any) -> dict[str, Any]:
    """Build the app under `env` and return its normalised tool surface plus metadata."""
    import fakeredis

    from mcp_server.bootstrap import build_app
    from mcp_server.config import Settings
    from mcp_server.infrastructure.redis_keyspace import RedisKeyspaceReader
    from tests.test_auth import auth_env, token, verifier
    from tests.test_interface import _post, result, rpc

    for key in [k for k in os.environ if k.startswith("MCP_")]:
        monkeypatch.delenv(key)  # the developer's shell must not change what gets snapshotted
    kwargs: dict[str, Any] = {}
    headers: dict[str, str] | None = None
    for key, value in env.items():
        if key == _AUTH:
            auth_env(monkeypatch, value)
            kwargs["token_verifier"] = verifier()
            headers = {"authorization": f"Bearer {token(scope='catalog:read redis:read redis:write')}"}
        else:
            monkeypatch.setenv(key, value)
    app = build_app(Settings(), keyspace_reader=RedisKeyspaceReader(fakeredis.FakeAsyncRedis()), **kwargs)
    tools = result(asyncio.run(_post(app, rpc("tools/list"), headers)))["tools"]
    return {"mcp_version": version("mcp"),
            "tools": {t["name"]: normalise(t) for t in sorted(tools, key=lambda t: t["name"])}}


def normalise(node: Any, in_map: bool = False) -> Any:
    """Drop generated noise keys and sort, without touching property *names* such as `title`."""
    if isinstance(node, dict):
        out = {}
        for key in sorted(node):
            if not in_map and key in _NOISE_KEYS:
                continue
            out[key] = normalise(node[key], in_map=(not in_map and key in _SCHEMA_MAPS))
        return out
    if isinstance(node, list):
        return [normalise(v) for v in node]
    return node


def load(name: str) -> dict[str, Any] | None:
    path = SNAPSHOT_DIR / f"{name}.json"
    return json.loads(path.read_text()) if path.exists() else None


def save(name: str, snapshot: dict[str, Any]) -> None:
    SNAPSHOT_DIR.mkdir(exist_ok=True)
    (SNAPSHOT_DIR / f"{name}.json").write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n")


@dataclass
class Diff:
    breaking: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)  # needs review and a snapshot update
    descriptions: list[str] = field(default_factory=list)  # behaviour-affecting; rerun paid evals

    @property
    def empty(self) -> bool:
        return not (self.breaking or self.changed or self.descriptions)


def diff(old: dict[str, Any], new: dict[str, Any]) -> Diff:
    """Classify differences between two snapshots' `tools` maps."""
    d = Diff()
    for name in sorted(old.keys() - new.keys()):
        d.breaking.append(f"{name}: tool removed or renamed")
    for name in sorted(new.keys() - old.keys()):
        d.changed.append(f"{name}: tool added")
    for name in sorted(old.keys() & new.keys()):
        o, n = old[name], new[name]
        if o.get("description") != n.get("description"):
            d.descriptions.append(f"{name}: description")
        if o.get("annotations") != n.get("annotations"):
            # Losing readOnlyHint or gaining destructiveHint changes what clients may auto-approve.
            oa, na = o.get("annotations", {}), n.get("annotations", {})
            if oa.get("readOnlyHint") and not na.get("readOnlyHint") or na.get("destructiveHint"):
                d.breaking.append(f"{name}: annotations now allow side effects")
            else:
                d.changed.append(f"{name}: annotations")
        _schema(o.get("inputSchema", {}), n.get("inputSchema", {}), f"{name}.input", "input", d)
        _schema(o.get("outputSchema", {}), n.get("outputSchema", {}), f"{name}.output", "output", d)
    return d


def _schema(o: Any, n: Any, path: str, direction: str, d: Diff) -> None:
    if o == n:
        return
    if not isinstance(o, dict) or not isinstance(n, dict):
        d.changed.append(f"{path}: {o!r} -> {n!r} (review by hand)")
        return
    if o.get("description") != n.get("description"):
        d.descriptions.append(f"{path}: description")

    op, np_ = o.get("properties", {}), n.get("properties", {})
    oreq, nreq = set(o.get("required", [])), set(n.get("required", []))
    for prop in sorted(op.keys() - np_.keys()):
        kind = "argument" if direction == "input" else "output field"
        d.breaking.append(f"{path}.{prop}: {kind} removed")
    for prop in sorted(np_.keys() - op.keys()):
        if direction == "input" and prop in nreq:
            d.breaking.append(f"{path}.{prop}: new required argument")
        else:
            d.changed.append(f"{path}.{prop}: added")
    for prop in sorted(op.keys() & np_.keys()):
        if direction == "input" and prop in nreq - oreq:
            d.breaking.append(f"{path}.{prop}: argument is now required")
        if direction == "output" and prop in oreq - nreq:
            d.breaking.append(f"{path}.{prop}: output field is no longer guaranteed")
        _schema(op[prop], np_[prop], f"{path}.{prop}", direction, d)

    for key in ("$defs", "definitions"):
        od, nd = o.get(key, {}), n.get(key, {})
        for name in sorted(od.keys() | nd.keys()):
            _schema(od.get(name, {}), nd.get(name, {}), f"{path}.{key}.{name}", direction, d)
    for key in ("items", "additionalProperties"):
        if key in o or key in n:
            _schema(o.get(key, {}), n.get(key, {}), f"{path}.{key}", direction, d)
    for key in ("anyOf", "oneOf", "allOf"):
        ol, nl = o.get(key, []), n.get(key, [])
        if ol != nl:
            if len(ol) == len(nl):
                for i, (a, b) in enumerate(zip(ol, nl, strict=True)):
                    _schema(a, b, f"{path}.{key}[{i}]", direction, d)
            else:
                d.changed.append(f"{path}.{key}: variants changed (review by hand)")

    _keywords(o, n, path, direction, d)


def _keywords(o: dict[str, Any], n: dict[str, Any], path: str, direction: str, d: Diff) -> None:
    handled = {"description", "properties", "required", "$defs", "definitions", "items",
               "additionalProperties", "anyOf", "oneOf", "allOf"}
    for key in sorted((o.keys() | n.keys()) - handled):
        ov, nv = o.get(key), n.get(key)
        if ov == nv:
            continue
        narrower = _is_narrower(key, ov, nv)
        # Narrowing an input rejects calls that used to work; widening an output surprises clients.
        if narrower is None:
            d.changed.append(f"{path}: {key} changed {ov!r} -> {nv!r} (review by hand)")
        elif narrower == (direction == "input"):
            d.breaking.append(f"{path}: {key} {ov!r} -> {nv!r}")
        else:
            d.changed.append(f"{path}: {key} {ov!r} -> {nv!r}")


def _is_narrower(key: str, ov: Any, nv: Any) -> bool | None:
    """True if `nv` accepts fewer values than `ov`, False if more, None if unknown."""
    numeric = all(isinstance(v, int | float) and not isinstance(v, bool) for v in (ov, nv))
    if key in _LOWER_IS_NARROWER | _HIGHER_IS_NARROWER:
        if ov is None:
            return True
        if nv is None:
            return False
        if numeric:
            return nv < ov if key in _LOWER_IS_NARROWER else nv > ov
        return None
    if key in {"enum", "type"}:
        os_, ns = (set(v) if isinstance(v, list) else {v} for v in (ov, nv))
        if ov is None:
            return True
        if nv is None:
            return False
        if ns < os_:
            return True
        # A strict superset widens; disjoint or overlapping sets drop some old values.
        return not ns > os_
    if key in {"pattern", "format", "const"}:
        return nv is not None
    return None
