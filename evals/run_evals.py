"""Model eval: does Claude pick the right MCP tool with valid arguments?

Tools are read from the server itself (tools/list over in-process HTTP), so the eval
always tests the descriptions and schemas that ship.

    .venv/bin/python evals/run_evals.py --dry-run     # validate cases offline, no API calls
    .venv/bin/python evals/run_evals.py               # real run: calls the Claude API (costs money)

Exit code is non-zero when the pass rate is below --threshold (default 0.9), so CI can gate on it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import httpx2 as httpx  # noqa: E402

from mcp_server import __version__  # noqa: E402
from mcp_server.bootstrap import build_app  # noqa: E402
from mcp_server.config import Settings  # noqa: E402

MODEL = "claude-opus-5-5"
SYSTEM = ("You are a shopping assistant for a product catalog. Use the tools when they help "
          "answer the question. If no tool fits, answer directly without calling a tool.")
CASES = ROOT / "evals" / "cases.jsonl"
RESULTS = ROOT / "evals" / "results"

# The Redis tools are opt-in, so they have their own suite, run with the tools enabled.
SUITES = {
    "catalog": {"cases": CASES, "system": SYSTEM, "redis_tools": False},
    "redis": {"cases": ROOT / "evals" / "redis_cases.jsonl", "redis_tools": True,
              "system": ("You help a developer debug their application's Redis. Use the read-only Redis "
                         "tools when they help. If no tool fits, answer directly without calling a tool.")},
    # Write tools exist only in readwrite mode (decision 0012), which needs auth: listed with
    # placeholder auth settings (tools/list needs no token in optional mode, nothing is verified).
    "redis-writes": {"cases": ROOT / "evals" / "redis_write_cases.jsonl", "redis_tools": True, "writes": True,
                     "system": ("You help a developer manage their application's Redis. Writes are two-step: "
                                "the first call previews the change; apply it only after the user agrees. "
                                "If no tool fits, answer directly without calling a tool.")},
}

PLACEHOLDER_AUTH = {"mode": "optional", "issuer": "https://login.example.com/",
                    "jwks_url": "https://login.example.com/jwks", "resource_url": "https://mcp.example.com/mcp"}


def load_cases(suite: str = "catalog") -> list[dict]:
    path = SUITES[suite]["cases"]
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


async def _list_tools(suite: str = "catalog") -> list[dict]:
    settings = Settings()
    if SUITES[suite]["redis_tools"]:
        # tools/list never connects to Redis, so no server is needed here.
        settings = replace(settings, redis_tools=replace(settings.redis_tools, enabled=True))
    if SUITES[suite].get("writes"):
        rt = replace(settings.redis_tools, mode="readwrite", key_prefix="app:", write_patterns=["app:*"],
                     confirm_secret="eval-placeholder-secret-not-used-for-anything")
        settings = replace(settings, redis_tools=rt, auth=replace(settings.auth, **PLACEHOLDER_AUTH))
    app = build_app(settings)
    env = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
           "io.modelcontextprotocol/clientCapabilities": {}}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": env}}
    headers = {"accept": "application/json, text/event-stream", "content-type": "application/json",
               "host": "localhost:8000", "mcp-protocol-version": "2026-07-28", "mcp-method": "tools/list"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as c:
        async with app.app.router.lifespan_context(app.app):
            resp = await c.post("/mcp", json=body, headers=headers)
    resp.raise_for_status()
    return resp.json()["result"]["tools"]


def mcp_tools_to_claude(tools: list[dict]) -> list[dict]:
    return [{"name": t["name"], "description": t.get("description", ""), "input_schema": t["inputSchema"]}
            for t in tools]


def validate_cases(cases: list[dict], tools: list[dict]) -> list[str]:
    """Offline checks: expected tools exist and expected args are real, schema-valid parameters."""
    by_name = {t["name"]: t for t in tools}
    errors, seen = [], set()
    for case in cases:
        cid = case.get("id")
        if cid in seen:
            errors.append(f"{cid}: duplicate id")
        seen.add(cid)
        exp = case.get("expect", {})
        tool = exp.get("tool")
        if tool is None:
            continue
        if tool not in by_name:
            errors.append(f"{cid}: unknown tool {tool}")
            continue
        props = by_name[tool]["inputSchema"].get("properties", {})
        for arg, value in exp.get("args", {}).items():
            if arg not in props:
                errors.append(f"{cid}: {tool} has no parameter {arg}")
                continue
            enum = _enum(props[arg])
            if enum and value not in enum:
                errors.append(f"{cid}: {arg}={value!r} not in {enum}")
        if "query_contains" in exp and "query" not in props:
            errors.append(f"{cid}: query_contains used but {tool} has no query")
    return errors


def _enum(prop: dict):
    if "enum" in prop:
        return prop["enum"]
    for alt in prop.get("anyOf", []):
        if "enum" in alt:
            return alt["enum"]
    return None


def grade(case: dict, tool_calls: list[dict]) -> tuple[bool, str]:
    exp = case["expect"]
    if exp["tool"] is None:
        return (not tool_calls, "ok" if not tool_calls else f"unexpected call {tool_calls[0]['name']}")
    if not tool_calls:
        return False, "no tool call"
    call = tool_calls[0]
    if call["name"] != exp["tool"]:
        return False, f"called {call['name']}, expected {exp['tool']}"
    args = call["input"]
    for k, v in exp.get("args", {}).items():
        got = args.get(k)
        if (got.upper() if isinstance(got, str) and k == "sku" else got) != v:
            return False, f"{k}={got!r}, expected {v!r}"
    needle = exp.get("query_contains")
    if needle and needle.lower() not in str(args.get("query", "")).lower():
        return False, f"query={args.get('query')!r} lacks {needle!r}"
    return True, "ok"


def run_case(client, anthropic, tools: list[dict], case: dict, system: str = SYSTEM) -> dict:
    start = time.perf_counter()
    try:
        # Server-side refusal fallback (opt-in default for this model), routed by refusal category.
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=4096,
            system=system,
            tools=tools,
            output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": case["prompt"]}],
        )
    except anthropic.RateLimitError as e:
        return {"id": case["id"], "passed": False, "reason": f"rate limited: {e.message}"}
    except anthropic.APIStatusError as e:
        return {"id": case["id"], "passed": False, "reason": f"API error {e.status_code}: {e.message}"}
    except anthropic.APIConnectionError:
        return {"id": case["id"], "passed": False, "reason": "network error"}

    if resp.stop_reason == "refusal":
        return {"id": case["id"], "passed": False, "reason": "refusal"}
    calls = [{"name": b.name, "input": b.input} for b in resp.content if b.type == "tool_use"]
    passed, reason = grade(case, calls)
    return {"id": case["id"], "passed": passed, "reason": reason, "calls": calls,
            "input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens,
            "latency_s": round(time.perf_counter() - start, 2)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="validate cases offline; no API calls")
    ap.add_argument("--threshold", type=float, default=0.9)
    ap.add_argument("--only", help="comma-separated case ids")
    ap.add_argument("--suite", choices=sorted(SUITES), default="catalog")
    opts = ap.parse_args()

    cases = load_cases(opts.suite)
    if opts.only:
        wanted = set(opts.only.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    mcp_tools = asyncio.run(_list_tools(opts.suite))
    errors = validate_cases(cases, mcp_tools)
    if errors:
        print("Invalid cases:\n  " + "\n  ".join(errors))
        return 2
    if opts.dry_run:
        print(f"{len(cases)} cases valid against {len(mcp_tools)} tools (server {__version__}). No API calls made.")
        return 0

    import anthropic

    client = anthropic.Anthropic()
    tools = mcp_tools_to_claude(mcp_tools)
    results = [run_case(client, anthropic, tools, c, SUITES[opts.suite]["system"]) for c in cases]
    passed = sum(r["passed"] for r in results)
    rate = passed / len(results) if results else 0.0
    for r in results:
        print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['id']:<26} {r['reason']}")
    in_tok = sum(r.get("input_tokens", 0) for r in results)
    out_tok = sum(r.get("output_tokens", 0) for r in results)
    print(f"\nPass rate: {passed}/{len(results)} = {rate:.0%} (threshold {opts.threshold:.0%})")
    print(f"Tokens: {in_tok} in / {out_tok} out")

    RESULTS.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS / f"{__version__}-{opts.suite}-{stamp}.json"
    out.write_text(json.dumps({"server_version": __version__, "model": MODEL, "pass_rate": rate,
                               "passed": passed, "total": len(results), "input_tokens": in_tok,
                               "output_tokens": out_tok, "results": results}, indent=2))
    print(f"Saved {out.relative_to(ROOT)}")
    return 0 if rate >= opts.threshold else 1


if __name__ == "__main__":
    sys.exit(main())
