"""ASGI middleware: request IDs, client identification, rate limiting, body cap, access logs."""

from __future__ import annotations

import hashlib
import json
import logging
import time

import asyncio
import contextlib

from ..infrastructure import observability as obs
from ..config import Settings
from ..infrastructure.request_context import request_id_var, resolve_request_id
from ..infrastructure.ratelimit import TokenBucketLimiter, build_limiters

log = logging.getLogger("mcp_server.access")

PASSTHROUGH_PATHS = {"/healthz", "/readyz", "/metrics"}


ENVELOPE_VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
HEADER_MISMATCH = -32020


def _parse(body: bytes) -> dict | None:
    try:
        msg = json.loads(body)
    except ValueError:
        return None
    return msg if isinstance(msg, dict) else None


def _envelope_version(msg: dict | None):
    """Protocol version from params._meta, or None (legacy-era request / not JSON)."""
    if msg and isinstance(msg.get("params"), dict):
        meta = msg["params"].get("_meta")
        if isinstance(meta, dict):
            return meta.get(ENVELOPE_VERSION_KEY), msg.get("id")
    return None


def _tool_call(msg: dict | None):
    """(tool name, canonical args fingerprint) for tools/call requests, else None."""
    if not msg or msg.get("method") != "tools/call" or not isinstance(msg.get("params"), dict):
        return None
    name = str(msg["params"].get("name", ""))[:128]
    args = json.dumps(msg["params"].get("arguments", {}), sort_keys=True, default=str)
    return name, hashlib.sha256(args.encode()).hexdigest()[:16]


async def _read_body(receive, limit: int):
    chunks, size, more = [], 0, True
    while more:
        message = await receive()
        if message["type"] != "http.request":
            break
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
        more = message.get("more_body", False)
    return b"".join(chunks)


def client_key(scope, settings: Settings) -> str:
    """Identify the caller. Trust X-Forwarded-For only from configured proxies."""
    peer = (scope.get("client") or ("unknown", 0))[0]
    headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
    if peer in settings.trusted_proxies and "x-forwarded-for" in headers:
        peer = headers["x-forwarded-for"].split(",")[0].strip()
    # Optional client ID helps separate agents behind one NAT IP. Unauthenticated, so it is
    # combined with the IP rather than replacing it.
    cid = headers.get("x-client-id", "")[:64]
    return f"{peer}|{cid}" if cid else peer


async def _send_json(send, status: int, body: dict, extra_headers=()):
    data = json.dumps(body).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())]
    headers.extend(extra_headers)
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": data})


class GuardMiddleware:
    def __init__(self, app, settings: Settings, limiters=None):
        self.app = app
        self.settings = settings
        self.global_limiter, self.client_limiter = limiters or build_limiters(settings)
        self._slots = asyncio.Semaphore(settings.max_concurrency)
        # Phase 3: per-tool and loop limits. In-process: a client's bursts of one tool are
        # short, and the shared global/client limits in Redis remain the hard cap.
        self.tool_limiters = {t: TokenBucketLimiter(r) for t, r in settings.tool_rate_limits.items()}
        self.loop_limiter = (TokenBucketLimiter(settings.loop_max_repeats_per_min)
                             if settings.loop_max_repeats_per_min > 0 else None)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        start = time.perf_counter()
        incoming_id = next((v.decode() for k, v in scope.get("headers", []) if k.lower() == b"x-request-id"), None)
        request_id = resolve_request_id(incoming_id)
        token = request_id_var.set(request_id)
        # Put the final ID on the request itself so handlers running in SDK tasks
        # (where this contextvar is not inherited) can read it from the headers.
        scope["headers"] = [(k, v) for k, v in scope.get("headers", []) if k.lower() != b"x-request-id"]
        scope["headers"].append((b"x-request-id", request_id.encode()))
        key = client_key(scope, self.settings)
        status_holder = {"status": 0}
        path = scope.get("path", "")

        # Server span: continues the client's trace when it sends traceparent. Its own context
        # replaces the incoming one in the headers so tool spans (in SDK tasks) become children.
        spans = contextlib.ExitStack()
        http_span = None
        if obs.tracing_enabled() and path not in PASSTHROUGH_PATHS:
            incoming = {k.decode().lower(): v.decode() for k, v in scope["headers"]
                        if k.decode().lower() in obs.TRACE_HEADERS}
            http_span = spans.enter_context(obs.span(
                f"{scope.get('method')} {path}", parent_headers=incoming, server=True,
                **{"http.request.method": scope.get("method", ""), "url.path": path, "mcp.client": key}))
            scope["headers"] = [(k, v) for k, v in scope["headers"] if k.decode().lower() not in obs.TRACE_HEADERS]
            scope["headers"] += [(k.encode(), v.encode()) for k, v in obs.current_trace_headers().items()]

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + [(b"x-request-id", request_id.encode())]
            await send(message)

        try:
            # MCP 2026-07-28: sessions and the GET stream are gone; the endpoint is POST-only.
            if path.rstrip("/") == "/mcp" and scope.get("method") in ("GET", "DELETE"):
                return await _send_json(send_wrapper, 405, {"error": "method not allowed; use POST"},
                                        [(b"allow", b"POST")])

            if path not in PASSTHROUGH_PATHS:
                # Reject oversized bodies early using Content-Length when present.
                headers = dict(scope.get("headers", []))
                length = headers.get(b"content-length")
                if length and length.isdigit() and int(length) > self.settings.max_body_bytes:
                    return await _send_json(send_wrapper, 413, {"error": "request body too large"})

                for limiter, scope_name, label in ((self.global_limiter, "global", "global"),
                                                   (self.client_limiter, key, "client")):
                    decision = await limiter.check(scope_name)
                    if not decision.allowed:
                        obs.RATE_LIMITED.labels(label).inc()
                        return await _send_json(
                            send_wrapper,
                            429,
                            {"error": "rate limit exceeded", "retry_after_s": decision.retry_after_s},
                            [(b"retry-after", str(decision.retry_after_s).encode())],
                        )

            if path.rstrip("/") == "/mcp" and scope.get("method") == "POST":
                body = await _read_body(receive, self.settings.max_body_bytes)
                if body is None:
                    return await _send_json(send_wrapper, 413, {"error": "request body too large"})
                # MCP 2026-07-28: MCP-Protocol-Version header MUST match the envelope version.
                # (The SDK checks one direction; this covers both.)
                msg = _parse(body)
                found = _envelope_version(msg)
                if found and found[0] is not None:
                    req_headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
                    header_version = req_headers.get("mcp-protocol-version")
                    if header_version != found[0]:
                        return await _send_json(send_wrapper, 400, {
                            "jsonrpc": "2.0", "id": found[1],
                            "error": {"code": HEADER_MISMATCH,
                                      "message": "mcp-protocol-version header does not match the request envelope's protocol version"},
                        })
                call = _tool_call(msg)
                if call:
                    tool, fingerprint = call
                    limiter = self.tool_limiters.get(tool)
                    if limiter:
                        decision = limiter.check_sync(f"{key}|{tool}")
                        if not decision.allowed:
                            obs.RATE_LIMITED.labels("tool").inc()
                            return await _send_json(
                                send_wrapper, 429,
                                {"error": f"rate limit exceeded for tool {tool}", "retry_after_s": decision.retry_after_s},
                                [(b"retry-after", str(decision.retry_after_s).encode())])
                    if self.loop_limiter:
                        decision = self.loop_limiter.check_sync(f"{key}|{tool}|{fingerprint}")
                        if not decision.allowed:
                            obs.LOOPS_DETECTED.inc()
                            log.warning("agent loop detected", extra={"client": key, "tool": tool})
                            return await _send_json(
                                send_wrapper, 429,
                                {"error": "identical tool call repeated too often; change the arguments or stop retrying",
                                 "retry_after_s": decision.retry_after_s},
                                [(b"retry-after", str(decision.retry_after_s).encode())])
                replayed = False

                async def receive():  # replay the buffered body to the app
                    nonlocal replayed
                    if not replayed:
                        replayed = True
                        return {"type": "http.request", "body": body, "more_body": False}
                    return {"type": "http.disconnect"}

            scope.setdefault("state", {})["request_id"] = request_id
            if path in PASSTHROUGH_PATHS:
                return await self.app(scope, receive, send_wrapper)
            # Per-instance concurrency limit: fail fast instead of queueing forever (§3).
            if self._slots.locked():
                obs.OVERLOADED.inc()
                return await _send_json(send_wrapper, 503, {"error": "server busy, retry shortly"},
                                        [(b"retry-after", b"1")])
            async with self._slots:
                obs.IN_FLIGHT.inc()
                try:
                    await self.app(scope, receive, send_wrapper)
                finally:
                    obs.IN_FLIGHT.dec()
        finally:
            if http_span is not None:
                http_span.set_attribute("http.response.status_code", status_holder["status"])
                if status_holder["status"] >= 500:
                    from opentelemetry.trace import Status, StatusCode
                    http_span.set_status(Status(StatusCode.ERROR))
            spans.close()
            request_id_var.reset(token)
            elapsed = time.perf_counter() - start
            if path != "/metrics":
                obs.HTTP_REQUESTS.labels(path, str(status_holder["status"])).inc()
                obs.HTTP_LATENCY.labels(path).observe(elapsed)
            log.info(
                "request",
                extra={
                    "request_id": request_id,
                    "client": key,
                    "method": scope.get("method"),
                    "path": path,
                    "status": status_holder["status"],
                    "latency_ms": round(elapsed * 1000, 1),
                },
            )
