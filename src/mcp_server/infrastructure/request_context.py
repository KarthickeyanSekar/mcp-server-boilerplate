"""Per-request correlation ID, available to every layer's logs without passing it around."""

from __future__ import annotations

import contextvars
import re
import uuid

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)

# Accept a caller's ID only if it looks safe to log and echo (no header/log injection).
_SAFE_ID = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


def resolve_request_id(incoming: str | None) -> str:
    """Reuse the caller's X-Request-Id when valid, so one ID spans client, proxy and server."""
    if incoming and _SAFE_ID.match(incoming):
        return incoming
    return uuid.uuid4().hex
