"""Voice-first product finding: forgiving input, one call per intent, short spoken answers.

Voice users say "a mouse under twenty five bucks" and speech-to-text mishears names, so
this use case normalizes spoken numbers, matches words fuzzily, and returns a ready-to-say
sentence plus at most a few items. Depends only on the domain layer.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from ..domain.models import Product, ProductQuery
from ..domain.ports import ProductRepository

MAX_SPOKEN_ITEMS = 3
MAX_OPTIONS = 4
DEFAULT_DEADLINE_S = 1.5
TIMED_OUT_SPEECH = "Sorry, that's taking longer than usual. Shall I try again?"
_FUZZY_THRESHOLD = 0.8

_UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
          "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}
_SCALES = {"hundred": 100, "thousand": 1000}
_NUMBER_WORDS = set(_UNITS) | set(_TENS) | set(_SCALES) | {"a", "and"}
_STOPWORDS = {"a", "an", "the", "some", "any", "me", "i", "want", "need", "looking", "for", "find", "show",
              "do", "you", "have", "got", "is", "are", "there", "please", "can", "could", "get", "with",
              "in", "of", "and", "or", "one", "ones", "something", "stuff", "thing", "things", "buy",
              "dollars", "dollar", "bucks", "usd", "price", "priced", "cost", "costs", "that", "which",
              "stock", "available", "um", "uh", "er", "hmm", "like", "okay", "ok", "so", "well",
              "yeah", "hey", "hi", "hello", "just", "maybe", "kind", "sort"}
_PRICE_CUES = re.compile(r"\b(under|below|less than|cheaper than|max(?:imum)?|up to|at most|no more than)\s+"
                         r"\$?\s*(\d+(?:\.\d+)?)")
_STOCK_CUES = re.compile(r"\b(in stock|available now|available today|right now)\b")


def words_to_numbers(text: str) -> str:
    """'under a hundred and fifty bucks' -> 'under 150 bucks'. Leaves other words alone."""
    out: list[str] = []
    tokens = text.split()
    i = 0
    while i < len(tokens):
        if tokens[i] in _UNITS or tokens[i] in _TENS or (
                tokens[i] == "a" and i + 1 < len(tokens) and tokens[i + 1] in _SCALES):
            total, current, j = 0, 0, i
            while j < len(tokens) and tokens[j] in _NUMBER_WORDS:
                w = tokens[j]
                if w in _UNITS:
                    current += _UNITS[w]
                elif w in _TENS:
                    current += _TENS[w]
                elif w in _SCALES:
                    current = max(current, 1) * _SCALES[w]
                    if w == "thousand":
                        total, current = total + current, 0
                elif w == "a" and not (j + 1 < len(tokens) and tokens[j + 1] in _SCALES):
                    break
                j += 1
            while j > i and tokens[j - 1] in ("and", "a"):  # don't swallow a trailing "and"
                j -= 1
            out.append(str(total + current))
            i = j
        else:
            out.append(tokens[i])
            i += 1
    return " ".join(out)


@dataclass(frozen=True)
class SpokenRequest:
    terms: list[str]
    max_price: float | None = None
    in_stock_only: bool = False


def parse_utterance(text: str) -> SpokenRequest:
    """Pull a price ceiling and stock intent out of free speech; the rest become search terms."""
    t = re.sub(r"[^\w\s.$-]", " ", text.lower())
    t = words_to_numbers(t)
    max_price = None
    m = _PRICE_CUES.search(t)
    if m:
        max_price = float(m.group(2))
        t = t[:m.start()] + " " + t[m.end():]
    in_stock = bool(_STOCK_CUES.search(t))
    t = _STOCK_CUES.sub(" ", t)
    terms = [w for w in re.split(r"[\s-]+", t) if w and w not in _STOPWORDS and not w.replace(".", "").isdigit()]
    return SpokenRequest(terms=terms, max_price=max_price, in_stock_only=in_stock)


def _stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def _word_score(term: str, word: str) -> float:
    term, word = _stem(term), _stem(word)
    if term == word:
        return 1.0
    if len(term) >= 3 and (word.startswith(term) or term.startswith(word) and len(word) >= 3):
        return 0.9
    ratio = SequenceMatcher(None, term, word).ratio()
    return ratio if ratio >= _FUZZY_THRESHOLD else 0.0


def score(product: Product, terms: list[str]) -> float:
    """Average best-word match of each term against name + category. 0 means no term matched."""
    if not terms:
        return 0.0
    words = re.split(r"[\s-]+", f"{product.name} {product.category}".lower())
    per_term = [max((_word_score(t, w) for w in words), default=0.0) for t in terms]
    if not any(per_term):
        return 0.0
    return sum(per_term) / len(per_term)


def say_price(price: float) -> str:
    dollars, cents = int(price), round((price - int(price)) * 100)
    return f"{dollars} dollars" if cents == 0 else f"{dollars} dollars {cents}"


@dataclass(frozen=True)
class VoiceMatch:
    product: Product
    score: float


@dataclass(frozen=True)
class VoiceResult:
    speak: str
    matches: list[VoiceMatch] = field(default_factory=list)
    more_available: int = 0
    understood: SpokenRequest | None = None
    # Set when the request is too vague to answer: `speak` is then the question to ask,
    # `options` the short answers the caller can give, and no items are offered (no guessing).
    needs_clarification: bool = False
    options: list[str] = field(default_factory=list)
    # The catalog didn't answer within the voice deadline: `speak` offers a retry instead of silence.
    timed_out: bool = False


class VoiceSearchService:
    def __init__(self, repository: ProductRepository, max_items: int = MAX_SPOKEN_ITEMS,
                 deadline_s: float = DEFAULT_DEADLINE_S):
        self._repo = repository
        self._max_items = max_items
        # A caller hears silence while we wait; past about 2 s it sounds broken, so we stop at the
        # deadline even if the repository's own timeout and retries would wait longer.
        self._deadline_s = deadline_s

    async def find(self, utterance: str, max_price: float | None = None, in_stock_only: bool | None = None,
                   category: str | None = None, deadline_s: float | None = None) -> VoiceResult:
        req = parse_utterance(utterance)
        req = SpokenRequest(
            terms=req.terms,
            max_price=max_price if max_price is not None else req.max_price,
            in_stock_only=in_stock_only if in_stock_only is not None else req.in_stock_only,
        )
        # One downstream call; ranking happens here so a real backend only needs a broad filter.
        try:
            async with asyncio.timeout(deadline_s if deadline_s is not None else self._deadline_s):
                candidates = await self._repo.search(ProductQuery("", category, req.in_stock_only))
        except TimeoutError:
            return VoiceResult(speak=TIMED_OUT_SPEECH, understood=req, timed_out=True)
        if req.max_price is not None:
            candidates = [p for p in candidates if p.price <= req.max_price]
        ranked = sorted(
            (VoiceMatch(p, s) for p in candidates if (s := score(p, req.terms)) > 0),
            key=lambda m: (-m.score, not m.product.in_stock, m.product.price),
        )
        top = ranked[:self._max_items]
        options = self._clarify_options(req, ranked, candidates)
        if options:
            return VoiceResult(speak=self._question(req, options, len(ranked)), more_available=len(ranked),
                               understood=req, needs_clarification=True, options=options)
        return VoiceResult(speak=self._sentence(top, len(ranked), req), matches=top,
                           more_available=max(0, len(ranked) - len(top)), understood=req)

    def _clarify_options(self, req: SpokenRequest, ranked: list[VoiceMatch], candidates: list[Product]) -> list[str]:
        """Categories to offer when the request is too vague: no terms, nothing matched, or more
        matches than we can read out spread over several categories. Empty means answer directly."""
        if not req.terms or not ranked:
            return sorted({p.category for p in candidates})[:MAX_OPTIONS]
        if len(ranked) > self._max_items:
            cats: list[str] = []
            for m in ranked:  # best match first, so the likeliest category is offered first
                if m.product.category not in cats:
                    cats.append(m.product.category)
            if len(cats) > 1:
                return cats[:MAX_OPTIONS]
        return []

    @staticmethod
    def _question(req: SpokenRequest, options: list[str], total_matches: int) -> str:
        choices = options[0] if len(options) == 1 else ", ".join(options[:-1]) + f" or {options[-1]}"
        if not req.terms:
            return f"What kind of product are you looking for? For example {choices}."
        if total_matches == 0:
            limit = f" under {say_price(req.max_price)}" if req.max_price is not None else ""
            return (f"I couldn't find anything like that{limit}. "
                    f"Could you describe it another way, for example {choices}?")
        return f"I found {total_matches} options. Are you looking for {choices}?"

    @staticmethod
    def _sentence(top: list[VoiceMatch], total: int, req: SpokenRequest) -> str:
        if not top:  # nothing passed the filters, so there is no category worth offering
            limit = f" under {say_price(req.max_price)}" if req.max_price is not None else ""
            return f"I couldn't find anything like that{limit}. Could you describe it another way?"

        def item(m: VoiceMatch) -> str:
            stock = "" if m.product.in_stock else ", currently out of stock"
            return f"the {m.product.name} at {say_price(m.product.price)}{stock}"

        if total == 1:
            return f"I found one match: {item(top[0])}. Would you like more details?"
        listed = item(top[0]) if len(top) == 1 else ", ".join(item(m) for m in top[:-1]) + f", and {item(top[-1])}"
        intro = (f"I found {total} options. The top {len(top)} are" if len(top) > 1
                 else f"I found {total} options. The top 1 is") if total > len(top) else f"I found {total} options:"
        return f"{intro} {listed}. Which one sounds good?"
