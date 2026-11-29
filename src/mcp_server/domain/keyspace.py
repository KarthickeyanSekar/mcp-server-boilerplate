"""Keyspace inspection and guarded writes (decisions 0007, 0012): entities and ports. Pure Python."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

GLOB_CHARS = set("*?[]\\")


@dataclass(frozen=True)
class KeyInfo:
    key: str
    type: str            # string | hash | list | set | zset | stream
    ttl_s: int | None    # None = no expiry
    size: int            # length in bytes (string) or number of elements


@dataclass(frozen=True)
class StringValue:
    key: str
    value: str
    binary: bool         # not valid UTF-8; undecodable bytes shown as U+FFFD
    truncated: bool
    length: int          # full length in bytes
    ttl_s: int | None


@dataclass(frozen=True)
class HashValue:
    key: str
    fields: dict[str, str]
    total_fields: int
    truncated: bool


@dataclass(frozen=True)
class ListSlice:
    key: str
    items: list[str]
    start: int
    length: int
    truncated: bool


@dataclass(frozen=True)
class StreamEntry:
    id: str
    fields: dict[str, str]


@dataclass(frozen=True)
class StreamPage:
    key: str
    entries: list[StreamEntry]
    length: int
    next_start: str | None   # pass as `start` to continue; None = no more


@dataclass(frozen=True)
class KeyScan:
    keys: list[str]
    next_cursor: int          # 0 = scan complete
    truncated: bool = False   # a batch returned more keys than the cap; narrow the pattern


@dataclass(frozen=True)
class KeyspaceStatus:
    mode: str
    key_prefix: str
    max_results: int
    connected: bool
    server_version: str | None = None
    tools: list[str] = field(default_factory=list)


class KeyspaceReader(Protocol):
    """Read-only access to a key-value store. Values are raw bytes."""

    async def key_type(self, key: str) -> str: ...          # "none" when missing
    async def ttl(self, key: str) -> int: ...               # -2 missing, -1 no expiry
    async def size(self, key: str, key_type: str) -> int: ...
    async def get(self, key: str) -> bytes | None: ...
    async def hscan(self, key: str, cursor: int, count: int) -> tuple[int, dict[bytes, bytes]]: ...
    async def lrange(self, key: str, start: int, stop: int) -> list[bytes]: ...
    async def xrange(self, key: str, start: str, end: str, count: int) -> list[tuple[bytes, dict[bytes, bytes]]]: ...
    async def scan(self, cursor: int, match: str, count: int) -> tuple[int, list[bytes]]: ...
    async def ping(self) -> bool: ...                       # False when unreachable
    async def server_version(self) -> str | None: ...       # None when unknown or not allowed


@dataclass(frozen=True)
class WriteResult:
    """Outcome of a write tool call: a preview (dry run) or an applied change (decision 0012)."""

    operation: str               # set | hset | del
    key: str
    applied: bool                # False = dry run: nothing was written
    before: str | None           # current value preview (None = key or field missing)
    after: str | None            # value after the write (None = deleted)
    confirmation: str | None = None   # pass back to apply exactly this change
    expires_in_s: int | None = None
    note: str = ""


class KeyspaceWriter(Protocol):
    """Single-key writes. Every call changes at most one key."""

    async def set(self, key: str, value: bytes, ttl_s: int | None) -> None: ...
    async def hset(self, key: str, field: str, value: bytes) -> None: ...
    async def hget(self, key: str, field: str) -> bytes | None: ...
    async def delete(self, key: str) -> int: ...
