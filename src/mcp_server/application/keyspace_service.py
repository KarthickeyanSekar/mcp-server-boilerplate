"""Use cases for inspecting a key-value store (decision 0007).

Rules that hold whatever the store: every key and pattern stays under the configured prefix,
values are decoded for the model, and every result is bounded.
"""

from __future__ import annotations

from ..domain.errors import KeyNotFound, KeyOutsidePrefix, WrongKeyType
from ..domain.keyspace import (
    GLOB_CHARS,
    HashValue,
    KeyInfo,
    KeyScan,
    KeyspaceReader,
    KeyspaceStatus,
    ListSlice,
    StreamEntry,
    StreamPage,
    StringValue,
)

COLLECTION_VALUE_CHARS = 1000   # per element of a hash, list or stream
SCAN_BATCH = 500                # COUNT hint per SCAN/HSCAN call
MAX_SCAN_CALLS = 10             # bound the work per tool call on a large keyspace


def _decode(raw: bytes, limit: int) -> tuple[str, bool, bool]:
    """(text, binary, truncated)."""
    try:
        text, binary = raw.decode("utf-8"), False
    except UnicodeDecodeError:
        text, binary = raw.decode("utf-8", errors="replace"), True
    if len(text) > limit:
        return text[:limit], binary, True
    return text, binary, False


def _short(raw: bytes) -> str:
    return _decode(raw, COLLECTION_VALUE_CHARS)[0]


class KeyspaceService:
    def __init__(self, reader: KeyspaceReader, *, mode: str, key_prefix: str, max_results: int,
                 max_value_chars: int, tools: list[str] | None = None):
        if GLOB_CHARS & set(key_prefix):
            raise ValueError("key prefix must not contain glob characters (* ? [ ] \\)")
        self._r = reader
        self.mode = mode
        self.prefix = key_prefix
        self.max_results = max_results
        self.max_value_chars = max_value_chars
        self.tools = tools or []

    # --- rules ---------------------------------------------------------------
    def _check_key(self, key: str) -> None:
        if not key.startswith(self.prefix):
            raise KeyOutsidePrefix(f"Key '{key}'", self.prefix)

    async def _expect(self, key: str, wanted: str) -> None:
        self._check_key(key)
        actual = await self._r.key_type(key)
        if actual == "none":
            raise KeyNotFound(key)
        if actual != wanted:
            raise WrongKeyType(key, actual)

    @staticmethod
    def _ttl(raw: int) -> int | None:
        return None if raw < 0 else raw

    # --- use cases -----------------------------------------------------------
    async def key_info(self, key: str) -> KeyInfo:
        self._check_key(key)
        key_type = await self._r.key_type(key)
        if key_type == "none":
            raise KeyNotFound(key)
        return KeyInfo(key, key_type, self._ttl(await self._r.ttl(key)), await self._r.size(key, key_type))

    async def get(self, key: str) -> StringValue:
        await self._expect(key, "string")
        raw = await self._r.get(key)
        if raw is None:  # expired between the two calls
            raise KeyNotFound(key)
        text, binary, truncated = _decode(raw, self.max_value_chars)
        return StringValue(key, text, binary, truncated, len(raw), self._ttl(await self._r.ttl(key)))

    async def hgetall(self, key: str) -> HashValue:
        await self._expect(key, "hash")
        fields: dict[str, str] = {}
        cursor, calls = 0, 0
        while True:
            cursor, batch = await self._r.hscan(key, cursor, SCAN_BATCH)
            calls += 1
            for f, v in batch.items():
                if len(fields) >= self.max_results:
                    break
                fields[_short(f)] = _short(v)
            if cursor == 0 or len(fields) >= self.max_results or calls >= MAX_SCAN_CALLS:
                break
        total = await self._r.size(key, "hash")
        return HashValue(key, fields, total, truncated=len(fields) < total)

    async def lrange(self, key: str, start: int, count: int) -> ListSlice:
        await self._expect(key, "list")
        count = min(count, self.max_results)
        items = await self._r.lrange(key, start, start + count - 1)
        length = await self._r.size(key, "list")
        return ListSlice(key, [_short(i) for i in items], start, length, truncated=start + len(items) < length)

    async def xrange(self, key: str, start: str, end: str, count: int) -> StreamPage:
        await self._expect(key, "stream")
        count = min(count, self.max_results)
        raw = await self._r.xrange(key, start, end, count + 1)  # one extra tells us whether more exist
        more = len(raw) > count
        raw = raw[:count]
        entries = [StreamEntry(_short(i), {_short(f): _short(v) for f, v in fields.items()}) for i, fields in raw]
        next_start = f"({entries[-1].id}" if more and entries else None
        return StreamPage(key, entries, await self._r.size(key, "stream"), next_start)

    async def scan_keys(self, pattern: str | None, cursor: int) -> KeyScan:
        pattern = pattern if pattern else self.prefix + "*"
        if not pattern.startswith(self.prefix):
            raise KeyOutsidePrefix(f"Pattern '{pattern}'", self.prefix)
        keys: list[str] = []
        truncated, calls = False, 0
        while True:
            cursor, batch = await self._r.scan(cursor, pattern, SCAN_BATCH)
            calls += 1
            found = [_short(k) for k in batch if _short(k).startswith(self.prefix)]
            room = self.max_results - len(keys)
            if len(found) > room:
                truncated = True
            keys.extend(found[:room])
            if cursor == 0 or len(keys) >= self.max_results or calls >= MAX_SCAN_CALLS:
                break
        return KeyScan(sorted(keys), cursor, truncated)

    async def status(self) -> KeyspaceStatus:
        connected = await self._r.ping()
        version = await self._r.server_version() if connected else None
        return KeyspaceStatus(self.mode, self.prefix, self.max_results, connected, version, self.tools)
