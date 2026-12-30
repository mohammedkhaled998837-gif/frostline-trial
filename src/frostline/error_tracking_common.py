"""Shared pieces for optional, opt-in error reporting.

The environment names, transport, URL and timeout validation, and
the redacted report builder live here so the webhook and Sentry
sinks in :mod:`frostline.error_tracking` share one definition of
what may leave the machine.
"""

from __future__ import annotations

import math
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

import frostline
from frostline import observability
from frostline.errors import FrostlineError
from frostline.timeutil import now_ts

WEBHOOK_URL_ENV = "FROSTLINE_ERROR_WEBHOOK_URL"
WEBHOOK_TOKEN_ENV = "FROSTLINE_ERROR_WEBHOOK_TOKEN"  # noqa: S105 - env var name, not a secret
WEBHOOK_TIMEOUT_ENV = "FROSTLINE_ERROR_WEBHOOK_TIMEOUT_SECONDS"
SENTRY_DSN_ENV = "FROSTLINE_SENTRY_DSN"
DEFAULT_TIMEOUT_SECONDS = 3.0
_MAX_TIMEOUT_SECONDS = 30.0
_MAX_MESSAGE_CHARS = 500
_MAX_PAYLOAD_BYTES = 16_384
_MAX_CONTEXT_STRING_CHARS = 500
_MAX_CONTEXT_ITEMS = 20
_MAX_CONTEXT_DEPTH = 4
_MAX_RESPONSE_BYTES = 65_536

# A transport delivers one encoded report. Tests inject a fake; the
# default posts JSON with urllib. Signature: (url, body, headers,
# timeout_seconds).
Transport = Callable[[str, bytes, Mapping[str, str], float], None]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: the token must only reach the configured URL."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _urllib_transport(url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> None:
    request = urllib.request.Request(  # noqa: S310 - scheme validated by caller
        url, data=body, headers=dict(headers), method="POST"
    )
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(request, timeout=timeout) as response:
        response.read(_MAX_RESPONSE_BYTES)


def _valid_webhook_url(url: str) -> bool:
    if any(ord(char) <= 32 or ord(char) == 127 for char in url):
        return False
    try:
        parsed = urllib.parse.urlparse(url)
        # Accessing .port raises for out-of-range or malformed ports.
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    # Credentials in the URL would leak into logs and proxies, and a
    # fragment is never sent to a server; both mean misconfiguration.
    return not parsed.username and not parsed.password and not parsed.fragment


def _timeout_seconds(environ: Mapping[str, str]) -> float:
    raw = environ.get(WEBHOOK_TIMEOUT_ENV, "").strip()
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS
    if not math.isfinite(value) or value <= 0:
        return DEFAULT_TIMEOUT_SECONDS
    return min(value, _MAX_TIMEOUT_SECONDS)


def _bounded(value: Any, depth: int = 0) -> Any:
    """Cap context size structurally so the payload stays small.

    Only plain JSON shapes survive: an arbitrary object's ``repr``
    can carry secrets (or an address), and a huge int cannot even
    be serialised, so both become placeholders.
    """
    if (
        value is None
        or isinstance(value, bool)
        or (isinstance(value, int) and abs(value) <= 10**15)
        or (isinstance(value, float) and math.isfinite(value))
    ):
        return value
    if isinstance(value, (int, str)):
        return "<large int>" if isinstance(value, int) else value[:_MAX_CONTEXT_STRING_CHARS]
    if depth < _MAX_CONTEXT_DEPTH and isinstance(value, Mapping):
        return {
            str(key)[:100]: _bounded(item, depth + 1)
            for key, item in list(value.items())[:_MAX_CONTEXT_ITEMS]
        }
    if depth < _MAX_CONTEXT_DEPTH and isinstance(value, (list, tuple)):
        return [_bounded(item, depth + 1) for item in list(value)[:_MAX_CONTEXT_ITEMS]]
    if isinstance(value, (Mapping, list, tuple)):
        return "..."
    return f"<{type(value).__name__}>"


def _scrub(value: Any, secret: str) -> Any:
    """Remove the exact configured token from report text.

    Keys are scrubbed as well as values, and a trailing fragment of
    the secret left by message truncation is stripped too. A secret
    shorter than eight characters is left alone: replacing it would
    mangle ordinary text (and it is too short to be a real token).
    """
    if len(secret) < 8:
        return value
    if isinstance(value, str):
        cleaned = value.replace(secret, "***")
        for cut in range(min(len(secret) - 1, len(cleaned)), 3, -1):
            if cleaned.endswith(secret[:cut]):
                cleaned = cleaned[: len(cleaned) - cut]
                break
            if cleaned.endswith(secret[:cut] + "..."):
                cleaned = cleaned[: len(cleaned) - cut - 3] + "..."
                break
        return cleaned
    if isinstance(value, dict):
        return {key.replace(secret, "***"): _scrub(item, secret) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub(item, secret) for item in value]
    return value


def build_error_report(
    exc: BaseException,
    context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The JSON-serialisable report for one failure, already redacted.

    ``context`` defaults to the bound log context (actor, command,
    database) so a report can be traced to who ran what, where.
    """
    fields = dict(context) if context is not None else observability.current_context()
    message = str(exc)
    if len(message) > _MAX_MESSAGE_CHARS:
        message = message[:_MAX_MESSAGE_CHARS] + "..."
    report: dict[str, Any] = {
        "event": "frostline.error",
        "timestamp": now_ts(),
        "version": frostline.__version__,
        "error": {
            "type": type(exc).__name__,
            "message": message,
            "exit_code": exc.exit_code if isinstance(exc, FrostlineError) else None,
        },
        "context": _bounded(fields),
    }
    return observability._redact(report)
