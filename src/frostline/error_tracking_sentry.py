"""The Sentry sink for optional, opt-in error reporting.

DSN parsing, envelope assembly, and delivery live here; the
webhook sink and the dispatcher stay in
:mod:`frostline.error_tracking`, and both sinks share the
redacted report from :mod:`frostline.error_tracking_common`.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import uuid
from collections.abc import Mapping
from typing import Any

import frostline
from frostline.error_tracking_common import (
    _MAX_PAYLOAD_BYTES,
    SENTRY_DSN_ENV,
    Transport,
    _scrub,
    _timeout_seconds,
    build_error_report,
)


def _parse_sentry_dsn(dsn: str) -> tuple[str, str, str] | None:
    """(ingest_url, public_key, project_id) for a Sentry DSN, or None.

    A DSN looks like ``https://<public-key>@<host>[:port]/<project>``
    (self-hosted installs may add a path prefix before the project
    id). Anything else is misconfiguration and ignored, matching the
    webhook rules: http/https only, no fragment, no password.
    """
    if any(ord(char) <= 32 or ord(char) == 127 for char in dsn):
        return None
    try:
        parsed = urllib.parse.urlparse(dsn)
        port = parsed.port
    except ValueError:
        return None
    segments = [part for part in parsed.path.split("/") if part]
    # The key rides in the X-Sentry-Auth header, so it must be a
    # plain token: a comma would inject extra auth fields and a
    # percent-escape would smuggle a different key than shown.
    # Prefix segments become part of the ingest path; dot segments
    # or escapes would walk it to a different endpoint on the host.
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or not parsed.username
        or parsed.password
        or parsed.fragment
        or parsed.query
        or not re.fullmatch(r"[A-Za-z0-9_-]+", parsed.username)
        or not segments
        or not (segments[-1].isascii() and segments[-1].isdigit())
        or any(
            segment in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._~-]+", segment)
            for segment in segments[:-1]
        )
    ):
        return None
    project_id = segments[-1]
    prefix = "/".join(segments[:-1])
    host = parsed.hostname
    if ":" in host:  # IPv6 literal needs brackets in a rebuilt URL
        host = f"[{host}]"
    authority = f"{host}:{port}" if port else host
    base = f"{parsed.scheme}://{authority}"
    if prefix:
        base = f"{base}/{prefix}"
    return f"{base}/api/{project_id}/envelope/", parsed.username, project_id


def build_sentry_envelope(
    exc: BaseException,
    dsn: str,
    context: Mapping[str, Any] | None = None,
) -> bytes:
    """One Sentry envelope carrying the redacted report as an event.

    The envelope format is three newline-separated JSON documents:
    envelope headers, item headers, then the event payload. The
    event mirrors :func:`build_error_report` (same redaction and
    bounds) in Sentry's exception shape, so grouping in Sentry works
    on the exception type and message.
    """
    report = build_error_report(exc, context)
    # Scrub before assembly: scrubbing the finished envelope would
    # change the payload length the item header declares, and a
    # short key would corrupt the JSON structure itself.
    parsed_dsn = _parse_sentry_dsn(dsn)
    if parsed_dsn is not None:
        report = _scrub(report, parsed_dsn[1])
    event_id = uuid.uuid4().hex
    event: dict[str, Any] = {
        "event_id": event_id,
        "timestamp": report["timestamp"],
        "platform": "python",
        "level": "error",
        "release": f"frostline@{frostline.__version__}",
        "exception": {
            "values": [
                {
                    "type": report["error"]["type"],
                    "value": report["error"]["message"],
                }
            ]
        },
        "extra": {"context": report["context"], "exit_code": report["error"]["exit_code"]},
    }
    payload = json.dumps(event).encode("utf-8")
    if len(payload) > _MAX_PAYLOAD_BYTES:
        event["extra"] = {"context": {"truncated": True}}
        payload = json.dumps(event).encode("utf-8")
    headers = {"event_id": event_id, "sent_at": report["timestamp"], "dsn": dsn}
    item = {"type": "event", "length": len(payload)}
    return (
        json.dumps(headers).encode("utf-8")
        + b"\n"
        + json.dumps(item).encode("utf-8")
        + b"\n"
        + payload
        + b"\n"
    )


def _send_sentry(
    exc: BaseException,
    context: Mapping[str, Any] | None,
    env: Mapping[str, str],
    send: Transport,
) -> bool:
    dsn = env.get(SENTRY_DSN_ENV, "").strip()
    if not dsn:
        return False
    parsed = _parse_sentry_dsn(dsn)
    if parsed is None:
        return False
    ingest_url, public_key, _project_id = parsed
    envelope = build_sentry_envelope(exc, dsn, context)
    headers = {
        "Content-Type": "application/x-sentry-envelope",
        "User-Agent": f"frostline/{frostline.__version__}",
        "X-Sentry-Auth": (
            "Sentry sentry_version=7, "
            f"sentry_client=frostline/{frostline.__version__}, "
            f"sentry_key={public_key}"
        ),
    }
    send(ingest_url, envelope, headers, _timeout_seconds(env))
    return True
