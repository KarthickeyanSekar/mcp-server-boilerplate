"""DownstreamHttpClient: one safe way to call any third-party JSON API (decision 0014).

Infrastructure layer: never imports application, interface or mcp. Adapters that implement domain
ports (a catalog, a booking engine, a CRM) build on this client instead of calling HTTP directly, so
every downstream gets the same protection:

- per-call timeout, retries with jittered backoff on timeouts, 429 and 5xx, and a circuit breaker;
- optional OAuth2 client-credentials tokens, cached and refreshed early, retried once on 401;
- optional daily call quota for paid APIs (threat T22);
- errors mapped for the caller: DownstreamUnavailable (retryable), DownstreamRejected (fix the input),
  DownstreamQuotaExceeded; 404 returns None;
- metrics per downstream; secrets, tokens and response bodies never logged.

Only idempotent requests (GET, or a search-style POST marked idempotent) are retried.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

import httpx2 as httpx

from ..domain.errors import DownstreamQuotaExceeded, DownstreamRejected, DownstreamUnavailable
from . import observability as obs
from .repository_decorators import DailyQuota
from .resilience import CircuitBreaker, CircuitOpenError, call_with_retry

log = logging.getLogger("mcp_server.downstream")


@dataclass(frozen=True)
class ClientCredentials:
    """OAuth2 client-credentials grant (RFC 6749 §4.4)."""
    token_url: str
    client_id: str
    client_secret: str = field(repr=False)
    scope: str = ""


class _Retryable(Exception):
    """429 or 5xx: worth another try."""


class DownstreamHttpClient:
    def __init__(self, base_url: str, *, name: str, timeout_s: float = 5.0,
                 credentials: ClientCredentials | None = None, client: httpx.AsyncClient | None = None,
                 breaker: CircuitBreaker | None = None, quota: DailyQuota | None = None, attempts: int = 3,
                 clock=time.monotonic):
        self._base = base_url.rstrip("/")
        self.name = name  # metric label and log field, e.g. "catalog-api"
        self._timeout_s = timeout_s
        self._credentials = credentials
        self._client = client or httpx.AsyncClient(timeout=timeout_s)
        self._breaker = breaker or CircuitBreaker()
        self._quota = quota
        self._attempts = attempts
        self._clock = clock
        self._token: str | None = None
        self._token_expires = 0.0
        self._token_lock = asyncio.Lock()

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker

    async def get_json(self, path: str, params: dict | None = None) -> dict | None:
        """GET and decode JSON. None on 404."""
        return await self._request("GET", path, params=params, idempotent=True)

    async def post_json(self, path: str, body: dict, *, idempotent: bool = False) -> dict | None:
        """POST JSON. Retried only when `idempotent` (e.g. a search endpoint that only reads)."""
        return await self._request("POST", path, json=body, idempotent=idempotent)

    async def _request(self, method: str, path: str, *, idempotent: bool, **kwargs) -> dict | None:
        if self._quota is not None and not self._quota.take():
            obs.DOWNSTREAM_CALLS.labels(self.name, "quota_exceeded").inc()
            raise DownstreamQuotaExceeded()
        start = time.perf_counter()
        outcome = "ok"

        async def once():
            resp = await self._send(method, path, **kwargs)
            if resp.status_code == 401 and self._credentials is not None:
                self._token = None  # revoked or expired early: refresh once
                resp = await self._send(method, path, **kwargs)
            return self._decode(resp)

        async def timed():
            return await asyncio.wait_for(once(), timeout=self._timeout_s)

        try:
            return await call_with_retry(timed, attempts=self._attempts if idempotent else 1, breaker=self._breaker,
                                         retry_on=(TimeoutError, ConnectionError, _Retryable, httpx.TransportError))
        except (TimeoutError, ConnectionError, CircuitOpenError, _Retryable, httpx.TransportError) as exc:
            outcome = "unavailable"
            raise DownstreamUnavailable(f"{self.name}: {type(exc).__name__}") from exc
        except DownstreamRejected:
            outcome = "rejected"
            raise
        except DownstreamUnavailable:
            outcome = "unavailable"
            raise
        finally:
            obs.DOWNSTREAM_CALLS.labels(self.name, outcome).inc()
            obs.DOWNSTREAM_LATENCY.labels(self.name).observe(time.perf_counter() - start)

    async def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        headers = {"Accept": "application/json"}
        if self._credentials is not None:
            headers["Authorization"] = f"Bearer {await self._access_token()}"
        with obs.span(f"downstream.{self.name}", **{"downstream.name": self.name, "http.method": method}):
            return await self._client.request(method, self._base + path, headers=headers, **kwargs)

    async def _access_token(self) -> str:
        async with self._token_lock:
            if self._token and self._clock() < self._token_expires:
                return self._token
            c = self._credentials
            data = {"grant_type": "client_credentials", "client_id": c.client_id, "client_secret": c.client_secret}
            if c.scope:
                data["scope"] = c.scope
            body = self._decode(await self._client.post(c.token_url, data=data))
            if not body or "access_token" not in body:
                raise DownstreamUnavailable(f"{self.name}: token response without access_token")
            self._token = body["access_token"]
            # Refresh a minute early (or halfway, for short tokens) so a token never expires mid-call.
            ttl = int(body.get("expires_in", 0))
            self._token_expires = self._clock() + max(0, min(ttl - 60, ttl // 2) if ttl > 120 else ttl // 2)
            return self._token

    def _decode(self, resp: httpx.Response) -> dict | None:
        status = resp.status_code
        if status == 429 or status >= 500:
            raise _Retryable(f"{status}")
        if status == 404:
            return None
        if status in (401, 403):
            # Our credentials are wrong or lack access: an operator problem, not the caller's.
            log.warning("downstream refused credentials", extra={"downstream": self.name, "status": status})
            raise DownstreamUnavailable(f"{self.name}: credentials refused")
        if status >= 400:
            # Never echo the body: it can repeat the caller's input or internal details.
            log.info("downstream rejected request", extra={"downstream": self.name, "status": status})
            raise DownstreamRejected()
        try:
            return resp.json()
        except ValueError as exc:
            raise DownstreamUnavailable(f"{self.name}: response is not JSON") from exc
