"""Identity and authorization (Phase 4, decision 0011). Pure Python: no framework or I/O imports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

# Scopes (decision 0011). Read scopes are granted to anonymous callers only in `optional` mode.
CATALOG_READ = "catalog:read"
REDIS_READ = "redis:read"
REDIS_WRITE = "redis:write"
ALL_SCOPES = (CATALOG_READ, REDIS_READ, REDIS_WRITE)


@dataclass(frozen=True)
class Principal:
    """Who is calling. `subject` is the token's `sub`; anonymous callers have none."""

    subject: str | None
    scopes: frozenset[str] = field(default_factory=frozenset)
    client_id: str | None = None

    @property
    def authenticated(self) -> bool:
        return self.subject is not None


class InvalidToken(Exception):
    """The bearer token is malformed, expired, for another audience, or badly signed.

    The message is safe to return to the caller: it never contains the token.
    """


class TokenVerifier(Protocol):
    async def verify(self, token: str) -> Principal: ...
