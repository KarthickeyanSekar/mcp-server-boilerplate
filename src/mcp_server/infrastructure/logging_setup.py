"""Structured JSON logging with redaction of sensitive fields (see docs/data-handling.md)."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

from .request_context import request_id_var

REDACT_KEYS = {"password", "token", "secret", "api_key", "authorization", "email", "phone"}
MAX_VALUE_CHARS = 200
_STD = set(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {"message", "asctime"}


def redact(value):
    if isinstance(value, dict):
        return {k: ("[REDACTED]" if k.lower() in REDACT_KEYS else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str) and len(value) > MAX_VALUE_CHARS:
        return value[:MAX_VALUE_CHARS] + "…"
    return value


_base_factory = logging.getLogRecordFactory()


def _record_factory(*args, **kwargs):
    """Stamp the request ID when the record is created (not when it is formatted), so
    every log line in a request carries it even if a handler formats it later."""
    record = _base_factory(*args, **kwargs)
    rid = request_id_var.get()
    if rid:
        record.request_id = rid
    return record


logging.setLogRecordFactory(_record_factory)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        payload.update(redact({k: v for k, v in record.__dict__.items() if k not in _STD}))
        if record.exc_info:
            payload["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(payload, default=str)


def configure(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
