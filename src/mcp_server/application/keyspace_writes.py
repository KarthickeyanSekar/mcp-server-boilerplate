"""Guarded single-key writes (decision 0012): preview first, then apply exactly what was previewed.

Every write is two calls. Without `confirmation` the call is a dry run: it validates the change,
shows the current value and returns a confirmation that is bound to this change, this caller and
the value it saw, and expires after CONFIRM_TTL_S. With the confirmation, the change is applied
only if the key still holds the value that was previewed (no lost updates). Repeating an applied
write is a no-op that reports success, so retries (nginx, clients) are safe.
"""

from __future__ import annotations

import fnmatch
import hashlib
import hmac
import time
from collections.abc import Callable

from ..domain.errors import ConfirmationInvalid, KeyOutsidePrefix, WriteNotAllowed, WrongKeyType
from ..domain.keyspace import KeyspaceReader, KeyspaceWriter, WriteResult

CONFIRM_TTL_S = 300
MAX_TTL_S = 30 * 24 * 3600
PREVIEW_CHARS = 500
MISSING = "<missing>"


def _preview(raw: bytes | None) -> str | None:
    if raw is None:
        return None
    text = raw.decode("utf-8", errors="replace")
    return text if len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS] + "…"


def _fp(raw: bytes | None) -> str:
    return MISSING if raw is None else hashlib.sha256(raw).hexdigest()


class KeyspaceWriteService:
    def __init__(self, reader: KeyspaceReader, writer: KeyspaceWriter, *, key_prefix: str,
                 allowed_patterns: list[str], max_value_bytes: int, secret: bytes,
                 clock: Callable[[], float] = time.time):
        if len(secret) < 32:
            raise ValueError("confirmation secret must be at least 32 bytes")
        self._r, self._w = reader, writer
        self.prefix = key_prefix
        self.patterns = allowed_patterns
        self.max_value_bytes = max_value_bytes
        self._secret = secret
        self._clock = clock

    # --- rules ---------------------------------------------------------------
    def _check_key(self, key: str) -> None:
        if not key.startswith(self.prefix):
            raise KeyOutsidePrefix(f"Key '{key}'", self.prefix)
        if not any(fnmatch.fnmatchcase(key, p) for p in self.patterns):
            raise WriteNotAllowed(f"Key '{key}' is not writable here. Writable patterns: {', '.join(self.patterns)}.")

    def _check_value(self, value: str) -> bytes:
        raw = value.encode("utf-8")
        if len(raw) > self.max_value_bytes:
            raise WriteNotAllowed(f"Value is {len(raw)} bytes; the limit is {self.max_value_bytes}.")
        return raw

    async def _expect_type(self, key: str, wanted: str) -> None:
        actual = await self._r.key_type(key)
        if actual not in ("none", wanted):
            raise WrongKeyType(key, actual)

    def _sign(self, exp: int, parts: list[str]) -> str:
        msg = "|".join([str(exp), *parts]).encode()
        return hmac.new(self._secret, msg, hashlib.sha256).hexdigest()[:32]

    def _issue(self, parts: list[str]) -> tuple[str, int]:
        exp = int(self._clock()) + CONFIRM_TTL_S
        return f"{exp}.{self._sign(exp, parts)}", CONFIRM_TTL_S

    def _verify(self, confirmation: str, parts: list[str]) -> None:
        exp_s, _, sig = confirmation.partition(".")
        if not exp_s.isdigit() or not hmac.compare_digest(sig, self._sign(int(exp_s), parts)):
            raise ConfirmationInvalid(
                "This confirmation does not match the change (different key, value, caller or preview). "
                "Call again without confirmation to preview the change.")
        if int(exp_s) < self._clock():
            raise ConfirmationInvalid("The confirmation has expired. Call again without confirmation to preview.")

    async def _two_step(self, op: str, key: str, parts: list[str], before: bytes | None, after: bytes | None,
                        confirmation: str | None, apply) -> WriteResult:
        # The confirmation binds the operation, its arguments, the caller and the value previewed.
        signed = [op, key, *parts, _fp(before)]
        if not confirmation:
            token, ttl = self._issue(signed)
            return WriteResult(op, key, False, _preview(before), _preview(after), token, ttl,
                               "Dry run: nothing was written. Show the user this change; if they agree, "
                               "call again with the same arguments and this confirmation.")
        try:
            self._verify(confirmation, signed)
        except ConfirmationInvalid:
            # Retry of a write that already went through: the value now equals `after`.
            exp_ok = confirmation.partition(".")[0].isdigit() and int(confirmation.partition(".")[0]) >= self._clock()
            if exp_ok and before == after:
                return WriteResult(op, key, True, _preview(before), _preview(after), note="Already applied.")
            raise
        await apply()
        return WriteResult(op, key, True, _preview(before), _preview(after), note="Applied.")

    # --- use cases -----------------------------------------------------------
    async def set(self, key: str, value: str, ttl_s: int | None, subject: str, confirmation: str | None) -> WriteResult:
        self._check_key(key)
        raw = self._check_value(value)
        if ttl_s is not None and not 1 <= ttl_s <= MAX_TTL_S:
            raise WriteNotAllowed(f"ttl_s must be between 1 and {MAX_TTL_S} seconds, or omitted for no expiry.")
        await self._expect_type(key, "string")
        before = await self._r.get(key)
        parts = [_fp(raw), str(ttl_s), subject]
        return await self._two_step("set", key, parts, before, raw, confirmation,
                                    lambda: self._w.set(key, raw, ttl_s))

    async def hset(self, key: str, field: str, value: str, subject: str, confirmation: str | None) -> WriteResult:
        self._check_key(key)
        raw = self._check_value(value)
        await self._expect_type(key, "hash")
        before = await self._w.hget(key, field)
        parts = [field, _fp(raw), subject]
        result = await self._two_step("hset", key, parts, before, raw, confirmation,
                                      lambda: self._w.hset(key, field, raw))
        return result

    async def delete(self, key: str, subject: str, confirmation: str | None) -> WriteResult:
        self._check_key(key)
        key_type = await self._r.key_type(key)
        # Only strings show their value in the preview; other types show their type.
        before = None if key_type == "none" else (await self._r.get(key) if key_type == "string"
                                                  else f"<{key_type}>".encode())
        if before is None and not confirmation:
            return WriteResult("del", key, False, None, None, note="Key does not exist; nothing to delete.")
        return await self._two_step("del", key, [subject], before, None, confirmation,
                                    lambda: self._w.delete(key))
