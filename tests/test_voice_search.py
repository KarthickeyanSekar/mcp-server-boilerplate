import asyncio
import json

import pytest

from mcp_server.application.voice_search import (VoiceSearchService, parse_utterance, say_price,
                                                 words_to_numbers)
from mcp_server.config import Settings
from mcp_server.bootstrap import build_app
from mcp_server.infrastructure.product_repository import InMemoryProductRepository

from .test_interface import _post, call, result, rpc


def find(utterance, **kw):
    return asyncio.run(VoiceSearchService(InMemoryProductRepository()).find(utterance, **kw))


@pytest.mark.parametrize("spoken,expected", [
    ("under twenty five bucks", "under 25 bucks"),
    ("under a hundred and fifty", "under 150"),
    ("two thousand", "2000"),
    ("mouse and keyboard", "mouse and keyboard"),
])
def test_words_to_numbers(spoken, expected):
    assert words_to_numbers(spoken) == expected


def test_parse_extracts_price_and_stock():
    req = parse_utterance("Do you have a wireless mouse under twenty five bucks in stock?")
    assert req.max_price == 25 and req.in_stock_only
    assert req.terms == ["wireless", "mouse"]


def test_finds_with_spoken_price():
    r = find("a mouse under twenty five dollars")
    assert [m.product.sku for m in r.matches] == ["SKU-1001"]
    assert "24 dollars 99" in r.speak


def test_tolerates_misheard_words():
    r = find("mechanical key bord")  # STT mishearing
    assert r.matches and r.matches[0].product.sku == "SKU-1002"


def test_plural_and_category_words_match():
    r = find("monitors")
    assert {m.product.sku for m in r.matches} == {"SKU-1003", "SKU-1007"}


def test_caps_items_and_reports_more():
    svc = VoiceSearchService(InMemoryProductRepository(), max_items=1)
    r = asyncio.run(svc.find("monitor"))
    assert len(r.matches) == 1 and r.more_available == 1
    assert r.speak.startswith("I found 2 options. The top 1")


def test_in_stock_preferred_and_out_of_stock_spoken():
    r = find("monitor")
    assert r.matches[0].product.in_stock
    assert "out of stock" in r.speak


def test_no_match_and_empty_terms_give_spoken_prompts():
    assert "describe it another way" in find("flux capacitor under ten bucks").speak
    assert find("um please").speak == "What kind of product are you looking for?"


def test_explicit_args_override_utterance():
    assert find("mouse under ten bucks", max_price=30).matches


def test_say_price():
    assert say_price(89.0) == "89 dollars" and say_price(149.5) == "149 dollars 50"


def test_find_products_tool_end_to_end():
    app = build_app(Settings())
    out = result(call(app, "find_products", {"utterance": "wireless mouse under twenty five bucks"}))
    data = out["structuredContent"]
    assert data["items"][0]["sku"] == "SKU-1001"
    assert data["items"][0]["price_spoken"] == "24 dollars 99"
    assert data["understood"]["max_price"] == 25
    assert len(json.dumps(data)) < 1024  # voice payload budget


def test_voice_tools_can_be_disabled(monkeypatch):
    monkeypatch.setenv("MCP_VOICE_TOOLS_ENABLED", "false")
    tools = result(asyncio.run(_post(build_app(Settings()), rpc("tools/list"))))["tools"]
    assert "find_products" not in {t["name"] for t in tools}
