import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from mcp_server.bootstrap import build_app
from mcp_server.config import Settings
from mcp_server.infrastructure import observability as obs
from tests.test_interface import call, result

CLIENT_TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
TRACEPARENT = f"00-{CLIENT_TRACE}-00f067aa0ba902b7-01"


@pytest.fixture
def spans(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(obs, "_tracer", provider.get_tracer("test"))
    monkeypatch.setenv("MCP_CACHE_TTL_S", "0")  # so the downstream is actually called
    return exporter


def by_name(exporter):
    return {s.name: s for s in exporter.get_finished_spans()}


def test_tool_call_joins_client_trace_and_nests(spans):
    result(call(build_app(Settings()), "get_product", {"sku": "SKU-1001"}, {"traceparent": TRACEPARENT}))
    s = by_name(spans)
    http, tool, down = s["POST /mcp"], s["tool.get_product"], s["downstream.get"]

    assert http.kind == SpanKind.SERVER
    assert format(http.context.trace_id, "032x") == CLIENT_TRACE  # continues the client's trace
    assert format(http.parent.span_id, "016x") == "00f067aa0ba902b7"
    assert tool.parent.span_id == http.context.span_id
    assert down.parent.span_id == tool.context.span_id
    assert http.attributes["http.response.status_code"] == 200
    assert tool.attributes["mcp.request_id"]


def test_without_traceparent_a_new_trace_starts(spans):
    result(call(build_app(Settings()), "get_product", {"sku": "SKU-1001"}))
    s = by_name(spans)
    assert s["POST /mcp"].parent is None
    assert s["tool.get_product"].context.trace_id == s["POST /mcp"].context.trace_id


def test_tracing_off_is_a_no_op():
    assert obs._tracer is None and obs.current_trace_headers() == {}
    with obs.span("x") as s:
        assert s is None
