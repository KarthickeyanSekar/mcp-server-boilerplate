"""Offline checks on the eval set (no API calls): runs on every test run so a tool
change that breaks an eval case is caught before anyone pays for an eval run."""

import asyncio
import importlib.util
import pathlib

spec = importlib.util.spec_from_file_location(
    "run_evals", pathlib.Path(__file__).parent.parent / "evals" / "run_evals.py")
run_evals = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_evals)


def test_eval_cases_match_live_tool_schemas():
    tools = asyncio.run(run_evals._list_tools())
    assert run_evals.validate_cases(run_evals.load_cases(), tools) == []


def test_eval_set_covers_every_tool_and_no_tool_cases():
    cases = run_evals.load_cases()
    expected = {c["expect"]["tool"] for c in cases}
    tools = {t["name"] for t in asyncio.run(run_evals._list_tools())}
    assert tools <= expected and None in expected


def test_grader():
    case = {"expect": {"tool": "get_product", "args": {"sku": "SKU-1004"}}}
    assert run_evals.grade(case, [{"name": "get_product", "input": {"sku": "sku-1004"}}])[0]
    assert not run_evals.grade(case, [{"name": "search_products", "input": {"query": "x"}}])[0]
    assert run_evals.grade({"expect": {"tool": None}}, [])[0]


def test_redis_suite_matches_tool_schemas_and_covers_every_redis_tool():
    tools = asyncio.run(run_evals._list_tools("redis"))
    cases = run_evals.load_cases("redis")
    assert run_evals.validate_cases(cases, tools) == []
    expected = {c["expect"]["tool"] for c in cases}
    assert {t["name"] for t in tools if t["name"].startswith("redis_")} <= expected and None in expected


def test_redis_write_suite_matches_schemas_and_covers_every_write_tool():
    tools = asyncio.run(run_evals._list_tools("redis-writes"))
    cases = run_evals.load_cases("redis-writes")
    assert run_evals.validate_cases(cases, tools) == []
    expected = {c["expect"]["tool"] for c in cases}
    assert {"redis_set", "redis_hset", "redis_del"} <= expected and None in expected
