"""Voice follow-ups: slow searches finish in the background, and results can be referred back to.

Application layer: depends on domain ports only. State lives in a ShortLivedStore with a short TTL,
bound to the caller, so any instance can answer and nothing outlives the conversation (decision 0013).
"""

from __future__ import annotations

import asyncio
import secrets
from dataclasses import asdict, dataclass

from ..domain.errors import (
    ChoiceOutOfRange,
    DomainError,
    DownstreamUnavailable,
    ProductNotFound,
    VoiceJobNotFound,
    VoiceResultNotFound,
)
from ..domain.models import Product
from ..domain.ports import ProductRepository, ShortLivedStore
from .voice_search import TIMED_OUT_SPEECH, SpokenRequest, VoiceMatch, VoiceResult, VoiceSearchService, say_price

STILL_LOOKING = "I'm still looking. Give me a moment and I'll check again."
CANCELLED = "Okay, I've stopped that search."
_PENDING, _DONE, _CANCELLED = "pending", "done", "cancelled"


@dataclass(frozen=True)
class SessionResult:
    """A VoiceResult plus the ids the caller uses to follow up."""
    result: VoiceResult
    result_id: str | None = None   # set when there are items to refer back to
    job_id: str | None = None      # set while the search is still running


@dataclass(frozen=True)
class MatchDetail:
    speak: str
    product: Product


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(12)}"  # unguessable: possession is part of the access check


def _to_dict(r: VoiceResult) -> dict:
    return asdict(r)


def _from_dict(d: dict) -> VoiceResult:
    u = d.get("understood")
    return VoiceResult(
        speak=d["speak"],
        matches=[VoiceMatch(Product(**m["product"]), m["score"]) for m in d.get("matches", [])],
        more_available=d.get("more_available", 0),
        understood=SpokenRequest(**u) if u else None,
        needs_clarification=d.get("needs_clarification", False),
        options=list(d.get("options", [])),
        timed_out=d.get("timed_out", False),
    )


class VoiceSessionService:
    def __init__(self, voice: VoiceSearchService, repository: ProductRepository, store: ShortLivedStore,
                 deadline_s: float, job_timeout_s: float, ttl_s: float, max_jobs: int):
        self._voice = voice
        self._repo = repository
        self._store = store
        self._deadline_s = deadline_s
        self._job_timeout_s = job_timeout_s
        self._ttl_s = ttl_s
        self._max_jobs = max_jobs
        self._tasks: dict[str, asyncio.Task] = {}  # jobs running on this instance, for cancel

    async def find(self, owner: str, utterance: str, max_price: float | None = None,
                   in_stock_only: bool | None = None, category: str | None = None) -> SessionResult:
        search = asyncio.ensure_future(
            self._voice.find(utterance, max_price, in_stock_only, category, deadline_s=self._job_timeout_s))
        done, _ = await asyncio.wait({search}, timeout=self._deadline_s)
        if done:
            return await self._answer(owner, search.result())
        if len(self._tasks) >= self._max_jobs:
            # Too many slow searches at once: don't pile up work, just tell the caller (spec R4 fallback).
            search.cancel()
            return SessionResult(VoiceResult(speak=TIMED_OUT_SPEECH, timed_out=True))
        job_id = _new_id("job")
        await self._store.put(f"job:{job_id}", {"owner": owner, "status": _PENDING}, self._ttl_s)
        self._tasks[job_id] = asyncio.ensure_future(self._finish(owner, job_id, search))
        return SessionResult(VoiceResult(speak=STILL_LOOKING, timed_out=True), job_id=job_id)

    async def check(self, owner: str, job_id: str) -> SessionResult:
        job = await self._job(owner, job_id)
        if job["status"] == _PENDING:
            return SessionResult(VoiceResult(speak=STILL_LOOKING, timed_out=True), job_id=job_id)
        if job["status"] == _CANCELLED:
            return SessionResult(VoiceResult(speak=CANCELLED))
        return SessionResult(_from_dict(job["result"]), result_id=job.get("result_id"))

    async def cancel(self, owner: str, job_id: str) -> bool:
        """Stop a running search. Returns False when it had already finished (nothing to stop)."""
        job = await self._job(owner, job_id)
        if job["status"] != _PENDING:
            return False
        task = self._tasks.pop(job_id, None)
        if task is not None:  # running here; on another instance it stops writing when it sees the flag
            task.cancel()
        await self._store.put(f"job:{job_id}", {"owner": owner, "status": _CANCELLED}, self._ttl_s)
        return True

    async def describe(self, owner: str, result_id: str, choice: int) -> MatchDetail:
        stored = await self._store.get(f"result:{result_id}")
        if stored is None or stored.get("owner") != owner:
            raise VoiceResultNotFound(result_id)
        skus = stored["skus"]
        if not 1 <= choice <= len(skus):
            raise ChoiceOutOfRange(choice, len(skus))
        product = await self._repo.get(skus[choice - 1])
        if product is None:  # removed from the catalog since the search
            raise ProductNotFound(skus[choice - 1])
        stock = "in stock" if product.in_stock else "currently out of stock"
        return MatchDetail(
            speak=f"The {product.name} is in {product.category}, costs {say_price(product.price)}, "
                  f"and is {stock}.",
            product=product)

    async def _answer(self, owner: str, result: VoiceResult) -> SessionResult:
        if not result.matches:
            return SessionResult(result)
        result_id = _new_id("res")
        await self._store.put(f"result:{result_id}",
                              {"owner": owner, "skus": [m.product.sku for m in result.matches]}, self._ttl_s)
        return SessionResult(result, result_id=result_id)

    async def _finish(self, owner: str, job_id: str, search: asyncio.Future) -> None:
        try:
            result = await search
        except asyncio.CancelledError:
            search.cancel()
            raise
        except (DownstreamUnavailable, DomainError):
            # Don't leave the caller polling forever; the catalog failure is spoken like a timeout.
            result = VoiceResult(speak=TIMED_OUT_SPEECH, timed_out=True)
        finally:
            self._tasks.pop(job_id, None)
        job = await self._store.get(f"job:{job_id}")
        if job is None or job.get("status") != _PENDING:  # cancelled elsewhere, or expired
            return
        answered = await self._answer(owner, result)
        await self._store.put(f"job:{job_id}", {"owner": owner, "status": _DONE, "result": _to_dict(result),
                                                "result_id": answered.result_id}, self._ttl_s)

    async def _job(self, owner: str, job_id: str) -> dict:
        job = await self._store.get(f"job:{job_id}")
        if job is None or job.get("owner") != owner:  # another caller's job looks like no job
            raise VoiceJobNotFound(job_id)
        return job

