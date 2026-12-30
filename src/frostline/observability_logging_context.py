"""Log context binding and secret redaction.

Split from ``observability_logging`` at the context seam;
``observability_logging`` re-exports these so callers keep one
import. Fields bound with :func:`bind_context` are attached to
every record emitted inside the block, and context values whose
keys look like secrets are redacted before they can reach a
handler.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

# Context keys containing any of these fragments never reach a handler
# with their real value; warehouse logs get shipped to places the
# database password should not.
_SECRET_FRAGMENTS = (
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "credential",
    "authorization",
    "bearer",
    "private_key",
    "session",
    "cookie",
    "dsn",
)
_REDACTED = "***"

_context: ContextVar[dict[str, Any] | None] = ContextVar("frostline_log_context", default=None)


def _redact_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _redact(value)
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    return value


def _redact(fields: Mapping[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in fields.items():
        lowered = str(key).lower()
        if any(fragment in lowered for fragment in _SECRET_FRAGMENTS):
            cleaned[key] = _REDACTED
        else:
            cleaned[key] = _redact_value(value)
    return cleaned


@contextmanager
def bind_context(**fields: Any) -> Iterator[None]:
    """Attach fields to every log record emitted inside the block.

    Nested binds merge, with inner values winning. Typical use is one
    bind per CLI invocation carrying ``actor``, ``command``, and
    ``db`` so a log line can always be traced to who ran what.
    """
    merged = {**(_context.get() or {}), **_redact(fields)}
    token = _context.set(merged)
    try:
        yield
    finally:
        _context.reset(token)


def current_context() -> dict[str, Any]:
    """A copy of the currently bound log context."""
    return dict(_context.get() or {})


class _ContextFilter(logging.Filter):
    """Stamp the bound context (plus per-record extras) onto records."""

    def filter(self, record: logging.LogRecord) -> bool:
        extra = getattr(record, "frostline_context", None)
        merged = dict(_context.get() or {})
        if isinstance(extra, Mapping):
            merged.update(_redact(extra))
        record.frostline_context = merged
        return True
