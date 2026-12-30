"""Optional, opt-in error reporting: webhook and/or Sentry.

Frostline is offline-first and ships no telemetry: with no
configuration this module does nothing at all. An operator who runs
several sites can point ``FROSTLINE_ERROR_WEBHOOK_URL`` at a small
HTTP endpoint they control and receive one JSON report per failed
command, which is enough to notice a site that keeps hitting the
same failure without logging in to look. Operators who already run
Sentry (hosted or self-hosted) can instead set
``FROSTLINE_SENTRY_DSN`` to their project DSN; reports are then
sent as Sentry envelopes to that project's ingest endpoint. Both
sinks may be configured at once; each is independent.

The rules that keep this safe to enable:

* **Disabled by default.** No URL in the environment means no
  network activity, ever.
* **Redacted.** The report passes through the same redaction as
  structured logging (:mod:`frostline.observability`), so context
  values whose keys look like secrets never leave the machine. The
  optional bearer token (``FROSTLINE_ERROR_WEBHOOK_TOKEN``) travels
  only in the ``Authorization`` header, never in the payload.
* **Best effort.** Reporting must never break the command that
  failed: a short timeout, every transport error swallowed, and a
  boolean result the caller may ignore.
* **Standard library only** in this module; no SDK dependency.

Only ``http`` and ``https`` URLs are accepted; anything else is
treated as misconfiguration and ignored rather than followed. URLs
carrying credentials or a fragment are likewise ignored (the Sentry
DSN's public key is the one exception: it is the credential Sentry
expects, and it travels only in the ``X-Sentry-Auth`` header),
redirects are never followed (a redirect could bounce a credential
to an internal address), the payload is size-bounded, and the
configured token and DSN key are scrubbed from the report text
itself in case a failure message quoted them.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from typing import Any

import frostline


def _send_webhook(
    exc: BaseException,
    context: Mapping[str, Any] | None,
    env: Mapping[str, str],
    send: Transport,
) -> bool:
    url = env.get(WEBHOOK_URL_ENV, "").strip()
    if not url or not _valid_webhook_url(url):
        return False
    headers = {
        "Content-Type": "application/json",
        "User-Agent": f"frostline/{frostline.__version__}",
    }
    token = env.get(WEBHOOK_TOKEN_ENV, "").strip()
    if any(ord(char) <= 32 or ord(char) == 127 for char in token):
        # Whitespace/control characters would enable header injection.
        return False
    if token:
        headers["Authorization"] = f"Bearer {token}"
    report = _scrub(build_error_report(exc, context), token)
    body = json.dumps(report).encode("utf-8")
    if len(body) > _MAX_PAYLOAD_BYTES:
        report["context"] = {"truncated": True}
        body = json.dumps(report).encode("utf-8")
    send(url, body, headers, _timeout_seconds(env))
    return True


def report_error(
    exc: BaseException,
    *,
    context: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
    transport: Transport | None = None,
) -> bool:
    """Send one error report to every configured sink.

    Returns ``True`` when at least one sink (webhook and/or Sentry)
    accepted the report without error. Never raises:
    misconfiguration and transport failures are indistinguishable
    from "not configured" to the caller, by design, and one sink
    failing never blocks the other.
    """
    env = os.environ if environ is None else environ
    send = transport if transport is not None else _urllib_transport
    delivered = False
    for sink in (_send_webhook, _send_sentry):
        delivered = _try_sink(sink, exc, context, env, send) or delivered
    return delivered


def _try_sink(
    sink: Callable[[BaseException, Mapping[str, Any] | None, Mapping[str, str], Transport], bool],
    exc: BaseException,
    context: Mapping[str, Any] | None,
    env: Mapping[str, str],
    send: Transport,
) -> bool:
    try:
        return sink(exc, context, env, send)
    except Exception:  # reporting must never break the failed command
        return False


from frostline.error_tracking_common import (  # noqa: E402,F401
    _MAX_CONTEXT_DEPTH,
    _MAX_CONTEXT_ITEMS,
    _MAX_CONTEXT_STRING_CHARS,
    _MAX_MESSAGE_CHARS,
    _MAX_PAYLOAD_BYTES,
    _MAX_RESPONSE_BYTES,
    _MAX_TIMEOUT_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
    SENTRY_DSN_ENV,
    WEBHOOK_TIMEOUT_ENV,
    WEBHOOK_TOKEN_ENV,
    WEBHOOK_URL_ENV,
    Transport,
    _bounded,
    _NoRedirect,
    _scrub,
    _timeout_seconds,
    _urllib_transport,
    _valid_webhook_url,
    build_error_report,
)
from frostline.error_tracking_sentry import (  # noqa: E402,F401
    _parse_sentry_dsn,
    _send_sentry,
    build_sentry_envelope,
)
