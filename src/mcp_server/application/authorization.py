"""Authorization policy: which scope each MCP request needs, and who may make it (decision 0011)."""

from __future__ import annotations

from dataclasses import dataclass

from ..domain.auth import CATALOG_READ, REDIS_READ, REDIS_WRITE, Principal

AUTH_MODES = ("off", "optional", "required")


def required_scope(method: str, name: str | None, write_tools: frozenset[str] = frozenset()) -> str | None:
    """The scope an MCP request needs, or None when any authenticated caller may make it.

    Tools are mapped by name: Redis tools need redis:read (or redis:write for the write tools);
    every other tool reads the catalog. Listing and discovery need no extra scope.
    """
    if method == "tools/call" and name:
        if name in write_tools:
            return REDIS_WRITE
        return REDIS_READ if name.startswith("redis_") else CATALOG_READ
    if method == "resources/read" and name:
        return REDIS_READ if name.startswith("redis://") else CATALOG_READ
    if method == "prompts/get" and name:
        return REDIS_READ if name.startswith("debug_redis") else CATALOG_READ
    return None


@dataclass(frozen=True)
class Decision:
    allowed: bool
    status: int = 200                # 401: authenticate first; 403: token lacks the scope
    missing_scope: str | None = None


class AuthorizationPolicy:
    def __init__(self, mode: str, anonymous_scopes: frozenset[str], write_tools: frozenset[str] = frozenset()):
        if mode not in AUTH_MODES:
            raise ValueError(f"auth mode must be one of {AUTH_MODES}; got {mode!r}")
        # Writes always need a real identity, whatever the anonymous scopes say.
        self.mode = mode
        self.anonymous_scopes = anonymous_scopes - {REDIS_WRITE}
        self.write_tools = write_tools

    def anonymous(self) -> Principal:
        return Principal(subject=None, scopes=self.anonymous_scopes if self.mode == "optional" else frozenset())

    def decide(self, principal: Principal, method: str, name: str | None) -> Decision:
        if self.mode == "off":
            return Decision(True)
        if not principal.authenticated and self.mode == "required":
            return Decision(False, 401)
        scope = required_scope(method, name, self.write_tools)
        if scope is None or scope in principal.scopes:
            return Decision(True)
        # Anonymous caller in optional mode asking for more than the anonymous scopes: log in.
        return Decision(False, 401 if not principal.authenticated else 403, scope)
