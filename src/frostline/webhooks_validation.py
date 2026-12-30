"""Validation and subscription helpers for webhooks.

Split from :mod:`frostline.webhooks_common` at the validation seam:
the shared constants, the ``clean_*`` input rules, secret scrubbing,
and subscription row presentation/lookup live here; payload
building, signing, and delivery rows live there. ``webhooks_common``
re-exports these names so existing callers keep one import path.
"""

from __future__ import annotations

import hashlib
import math
import re
import secrets
import sqlite3
import urllib.parse
from typing import Any

from frostline.db import fetch_one
from frostline.errors import NotFoundError, ValidationError
from frostline.timeutil import normalize_ts, now_ts

SECRET_PREFIX = "whsec_"  # noqa: S105 - a public marker, not a secret
SUBSCRIPTION_STATUSES = ("active", "paused")
DELIVERY_STATUSES = ("pending", "delivered", "failed")
MAX_ATTEMPTS = 6
RETRY_DELAYS_SECONDS = (60, 300, 900, 3600, 21600)
DEFAULT_TIMEOUT_SECONDS = 5.0

_EVENT_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
_MAX_PREFIXES = 20
_MAX_URL_CHARS = 2048
# Credential lookalikes that must never ride along in a payload or a
# stored transport error, wherever an operator pasted them.
_SECRET_LOOKALIKE_RE = re.compile(r"\b(?:whsec|flp)_[A-Za-z0-9_-]{8,}")


def scrub_secret_lookalikes(text: str) -> str:
    return _SECRET_LOOKALIKE_RE.sub(lambda match: match.group(0).split("_", 1)[0] + "_***", text)


def clean_moment(now: str | None) -> str:
    """Only ``None`` means the current time; falsy values are typed."""
    if now is None:
        return now_ts()
    if not isinstance(now, str):
        raise ValidationError(f"now must be a timestamp, got {now!r}")
    return normalize_ts(now, field="now")


def clean_timeout(timeout: object) -> float:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
        or timeout > 60
    ):
        raise ValidationError(f"timeout must be a number of seconds in (0, 60], got {timeout!r}")
    return float(timeout)


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def clean_url(url: object) -> str:
    if not isinstance(url, str) or not url.strip():
        raise ValidationError(f"url must be an http(s) URL, got {url!r}")
    cleaned = url.strip()
    if len(cleaned) > _MAX_URL_CHARS:
        raise ValidationError(f"url must be at most {_MAX_URL_CHARS} characters")
    if any(ord(char) <= 32 or ord(char) == 127 for char in cleaned):
        raise ValidationError("url must not contain whitespace or control characters")
    if "\\" in cleaned:
        # Other URL parsers treat a backslash as a path separator, so
        # the host this parser sees may not be the host they reach.
        raise ValidationError("url must not contain backslashes")
    try:
        parsed = urllib.parse.urlparse(cleaned)
        port = parsed.port  # raises for malformed or out-of-range ports
    except ValueError:
        raise ValidationError(f"url is not a well-formed URL: {cleaned!r}") from None
    if parsed.scheme not in ("http", "https"):
        raise ValidationError(f"url scheme must be http or https, got {parsed.scheme!r}")
    if not parsed.hostname:
        raise ValidationError(f"url must name a host, got {cleaned!r}")
    if "%" in parsed.hostname or parsed.hostname.startswith(".") or ".." in parsed.hostname:
        raise ValidationError(f"url host is not a plain hostname or address: {cleaned!r}")
    if port is not None and port < 1:
        raise ValidationError(f"url port must be between 1 and 65535, got {port}")
    # Credentials in the URL would leak into logs and proxies, and a
    # fragment is never sent to a server; both mean misconfiguration.
    # Authentication belongs in the signing secret, not the address.
    # An empty userinfo ("https://@host") is still userinfo.
    if parsed.username is not None or parsed.password is not None:
        raise ValidationError("url must not embed credentials; use the signing secret")
    if parsed.fragment:
        raise ValidationError("url must not carry a #fragment; fragments are never sent")
    return cleaned


def clean_prefixes(prefixes: object) -> tuple[str, ...]:
    if isinstance(prefixes, str) or not isinstance(prefixes, (list, tuple)):
        raise ValidationError(
            "event_prefixes must be a list of audit-action prefixes, "
            f"got {prefixes!r}; for example ['invoice', 'lot'] or ['*']"
        )
    cleaned: set[str] = set()
    star = False
    for prefix in prefixes:
        if not isinstance(prefix, str) or not prefix.strip():
            raise ValidationError(f"event prefix must be non-empty text, got {prefix!r}")
        value = prefix.strip().lower().rstrip(".")
        if value == "*":
            star = True
            continue
        if not _EVENT_RE.match(value):
            raise ValidationError(
                "event prefix must be dot-separated lowercase segments like "
                f"'invoice' or 'invoice.issued', or '*', got {prefix!r}"
            )
        cleaned.add(value)
    if star:
        # "*" subsumes the rest, but only after every entry was
        # validated; a typo beside it is still a typo.
        return ("*",)
    if not cleaned:
        raise ValidationError("a subscription needs at least one event prefix, or '*' for all")
    if len(cleaned) > _MAX_PREFIXES:
        raise ValidationError(f"at most {_MAX_PREFIXES} event prefixes per subscription")
    return tuple(sorted(cleaned))


def clean_event_type(event_type: object) -> str:
    if not isinstance(event_type, str) or not _EVENT_RE.match(event_type.strip().lower()):
        raise ValidationError(
            f"event_type must be an audit action like 'invoice.issued', got {event_type!r}"
        )
    return event_type.strip().lower()


def clean_secret(secret: object) -> str:
    if secret is None:
        return SECRET_PREFIX + secrets.token_urlsafe(32)
    if not isinstance(secret, str) or len(secret) < 16 or len(secret) > 256:
        raise ValidationError("secret must be 16-256 characters, or omitted to generate one")
    if any(ord(char) <= 32 or ord(char) == 127 for char in secret):
        raise ValidationError("secret must not contain whitespace or control characters")
    return secret


def matches_event(prefixes: tuple[str, ...] | list[str], event_type: str) -> bool:
    """Whether an event type falls under any subscribed prefix."""
    return any(
        prefix in ("*", event_type) or event_type.startswith(prefix + ".") for prefix in prefixes
    )


def present_subscription(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "name": str(row["name"]),
        "url": str(row["url"]),
        "event_prefixes": str(row["event_prefixes"]).split(","),
        "status": str(row["status"]),
        "secret_fingerprint": str(row["secret_prefix"]),
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
        "updated_at": str(row["updated_at"]),
        "updated_by": str(row["updated_by"]),
    }


def subscription_row(conn: sqlite3.Connection, subscription_id: int) -> sqlite3.Row:
    if isinstance(subscription_id, bool) or not isinstance(subscription_id, int):
        raise ValidationError(f"subscription id must be a whole number, got {subscription_id!r}")
    row = fetch_one(conn, "SELECT * FROM webhook_subscriptions WHERE id = ?", (subscription_id,))
    if row is None:
        raise NotFoundError("webhook subscription", subscription_id)
    return row
