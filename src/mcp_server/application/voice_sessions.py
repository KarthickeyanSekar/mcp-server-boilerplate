"""Voice follow-ups: slow searches finish in the background, and results can be referred back to.

Application layer: depends on domain ports only. State lives in a ShortLivedStore with a short TTL,
bound to the caller, so any instance can answer and nothing outlives the conversation (decision 0013).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from ..domain.errors import ChoiceOutOfRange, ProductNotFound, VoiceResultNotFound
from ..domain.models import Product
from ..domain.ports import ProductRepository
from .background_jobs import CANCELLED as JOB_CANCELLED
from .background_jobs import FAILED, PENDING, BackgroundJobs, new_id
from .voice_search import TIMED_OUT_SPEECH, SpokenRequest, VoiceMatch, VoiceResult, VoiceSearchService, say_price

STILL_LOOKING = "I'm still looking. Give me a moment and I'll check again."
CANCELLED = "Okay, I've stopped that search."
KIND = "find_products"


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
    def __init__(self, voice: VoiceSearchService, repository: ProductRepository, jobs: BackgroundJobs,
                 job_timeout_s: float, deadline_s: float | None = None):
        self._deadline_s = deadline_s  # None: the job runner's default (MCP_VOICE_DEADLINE_S)
        self._voice = voice
        self._repo = repository
        self._jobs = jobs
        self._job_timeout_s = job_timeout_s

    async def find(self, owner: str, utterance: str, max_price: float | None = None,
                   in_stock_only: bool | None = None, category: str | None = None) -> SessionResult:
        outcome = await self._jobs.run(owner, KIND, self._complete(owner, utterance, max_price, in_stock_only,
                                                                  category), deadline_s=self._deadline_s)
        if outcome.overloaded:
            return SessionResult(VoiceResult(speak=TIMED_OUT_SPEECH, timed_out=True))
        if outcome.job_id:
            return SessionResult(VoiceResult(speak=STILL_LOOKING, timed_out=True), job_id=outcome.job_id)
        return session_from_value(outcome.value)

    async def check(self, owner: str, job_id: str) -> SessionResult:
        job = await self._jobs.check(owner, KIND, job_id)
        if job.status == PENDING:
            return SessionResult(VoiceResult(speak=STILL_LOOKING, timed_out=True), job_id=job_id)
        if job.status == JOB_CANCELLED:
            return SessionResult(VoiceResult(speak=CANCELLED))
        if job.status == FAILED:
            return SessionResult(VoiceResult(speak=TIMED_OUT_SPEECH, timed_out=True))
        return session_from_value(job.value)

    async def describe(self, owner: str, result_id: str, choice: int) -> MatchDetail:
        stored = await self._jobs.store.get(f"result:{result_id}")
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

    async def _complete(self, owner: str, utterance: str, max_price: float | None, in_stock_only: bool | None,
                        category: str | None) -> dict:
        result = await self._voice.find(utterance, max_price, in_stock_only, category,
                                        deadline_s=self._job_timeout_s)
        result_id = None
        if result.matches:  # remember only SKUs; details are read fresh by describe_match
            result_id = new_id("res")
            await self._jobs.store.put(f"result:{result_id}",
                                       {"owner": owner, "skus": [m.product.sku for m in result.matches]},
                                       self._jobs.ttl_s)
        return {"result": _to_dict(result), "result_id": result_id}


def session_from_value(value: dict) -> SessionResult:
    return SessionResult(_from_dict(value["result"]), result_id=value.get("result_id"))
