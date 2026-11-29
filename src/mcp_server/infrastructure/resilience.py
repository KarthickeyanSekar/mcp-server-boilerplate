"""Retries with backoff + jitter, and a circuit breaker, for downstream calls."""

from __future__ import annotations

import asyncio
import random
import time


class CircuitOpenError(Exception):
    pass


class CircuitBreaker:
    """Opens after `failure_threshold` consecutive failures; lets one trial call
    through after `reset_timeout_s` (half-open)."""

    def __init__(self, failure_threshold: int = 5, reset_timeout_s: float = 30.0, clock=time.monotonic):
        self.failure_threshold = failure_threshold
        self.reset_timeout_s = reset_timeout_s
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def state(self) -> str:
        if self._opened_at is None:
            return "closed"
        return "half_open" if self._clock() - self._opened_at >= self.reset_timeout_s else "open"

    def before(self) -> None:
        if self.state == "open":
            raise CircuitOpenError("downstream circuit open")

    def success(self) -> None:
        self._failures = 0
        self._opened_at = None

    def failure(self) -> None:
        self._failures += 1
        if self.state == "half_open" or self._failures >= self.failure_threshold:
            self._opened_at = self._clock()


async def call_with_retry(fn, *, attempts: int = 3, base_delay_s: float = 0.1, max_delay_s: float = 1.0,
                          breaker: CircuitBreaker | None = None, retry_on=(asyncio.TimeoutError, ConnectionError)):
    """Call an async `fn`. Only use for idempotent operations."""
    for attempt in range(1, attempts + 1):
        if breaker:
            breaker.before()
        try:
            result = await fn()
        except retry_on:
            if breaker:
                breaker.failure()
            if attempt == attempts:
                raise
            delay = min(max_delay_s, base_delay_s * 2 ** (attempt - 1))
            await asyncio.sleep(random.uniform(0, delay))  # full jitter
        else:
            if breaker:
                breaker.success()
            return result
