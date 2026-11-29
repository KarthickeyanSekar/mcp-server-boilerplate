"""Prometheus metrics and optional OpenTelemetry tracing.

Tracing turns on only when OTEL_EXPORTER_OTLP_ENDPOINT is set, so local runs
need no collector.
"""

from __future__ import annotations

import contextlib
import os

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest

REGISTRY = CollectorRegistry()

HTTP_REQUESTS = Counter("mcp_http_requests_total", "HTTP requests", ["path", "status"], registry=REGISTRY)
HTTP_LATENCY = Histogram("mcp_http_request_seconds", "HTTP latency", ["path"], registry=REGISTRY,
                         buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10))
RATE_LIMITED = Counter("mcp_rate_limited_total", "Requests rejected with 429", ["limiter"], registry=REGISTRY)
OVERLOADED = Counter("mcp_overloaded_total", "Requests rejected with 503 (concurrency limit)", registry=REGISTRY)
IN_FLIGHT = Gauge("mcp_in_flight_requests", "Requests in progress", registry=REGISTRY)
TOOL_CALLS = Counter("mcp_tool_calls_total", "Tool calls", ["tool", "outcome"], registry=REGISTRY)
TOOL_LATENCY = Histogram("mcp_tool_call_seconds", "Tool latency", ["tool"], registry=REGISTRY,
                         buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10))
CIRCUIT_OPEN = Gauge("mcp_downstream_circuit_open", "1 when the downstream circuit is open", registry=REGISTRY)


def metrics_payload() -> tuple[bytes, str]:
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST


_tracer = None


def setup_tracing(service_version: str = "") -> None:
    global _tracer
    if not os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    attrs = {"service.name": os.getenv("OTEL_SERVICE_NAME", "mcp-server")}
    if service_version:
        attrs["service.version"] = service_version
    provider = TracerProvider(resource=Resource.create(attrs))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    _tracer = trace.get_tracer("mcp_server")


TRACE_HEADERS = ("traceparent", "tracestate")


def tracing_enabled() -> bool:
    return _tracer is not None


@contextlib.contextmanager
def span(name: str, parent_headers: dict | None = None, server: bool = False, **attrs):
    """Start a span. `parent_headers` (W3C traceparent/tracestate) sets the parent explicitly:
    the SDK runs tools in tasks that don't inherit our context, so it travels in the headers."""
    if _tracer is None:
        yield None
        return
    from opentelemetry import propagate, trace

    from .request_context import request_id_var

    rid = request_id_var.get()
    if rid:
        attrs = {**attrs, "mcp.request_id": rid}
    parent = propagate.extract(parent_headers) if parent_headers else None
    kind = trace.SpanKind.SERVER if server else trace.SpanKind.INTERNAL
    with _tracer.start_as_current_span(name, context=parent, kind=kind, attributes=attrs) as s:
        yield s


def current_trace_headers() -> dict[str, str]:
    """traceparent/tracestate for the current span, to hand to code running in another task."""
    if _tracer is None:
        return {}
    from opentelemetry import propagate

    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier

# Phase 3
CACHE_EVENTS = Counter("mcp_cache_events_total", "Repository cache lookups", ["result"], registry=REGISTRY)
QUOTA_USED = Gauge("mcp_downstream_quota_used", "Downstream calls used today", registry=REGISTRY)
QUOTA_REJECTED = Counter("mcp_downstream_quota_rejected_total", "Calls refused: daily quota exhausted", registry=REGISTRY)
LOOPS_DETECTED = Counter("mcp_agent_loops_detected_total", "Requests rejected as repeated identical calls", registry=REGISTRY)
QUOTA_LIMIT = Gauge("mcp_downstream_quota_limit", "Configured daily downstream call limit (0 = none)", registry=REGISTRY)

# Voice: how find_products answered, to see whether callers get answers or questions.
VOICE_OUTCOMES = Counter("mcp_voice_outcomes_total", "find_products results by outcome (answered, clarified, "
                         "no_match, timed_out)", ["outcome"], registry=REGISTRY)

# Third-party HTTP APIs called through DownstreamHttpClient (decision 0014).
DOWNSTREAM_CALLS = Counter("mcp_downstream_http_total", "Downstream HTTP calls by downstream and outcome "
                           "(ok, rejected, unavailable, quota_exceeded)", ["downstream", "outcome"], registry=REGISTRY)
DOWNSTREAM_LATENCY = Histogram("mcp_downstream_http_seconds", "Downstream HTTP latency, retries included",
                               ["downstream"], registry=REGISTRY,
                               buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30))
JOBS = Counter("mcp_background_jobs_total", "Tool calls by how they finished: in time, deferred to a job, or "
               "refused because too many jobs were running", ["tool", "outcome"], registry=REGISTRY)
