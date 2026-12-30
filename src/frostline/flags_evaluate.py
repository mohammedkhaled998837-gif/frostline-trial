"""Feature flag evaluation: precedence, rollout bucketing, reasons.

Split from :mod:`frostline.flags` at the size seam; the register
and override writers live there, the judgement lives here, and
``flags`` re-exports these names so callers see one module.

Precedence is total and boring on purpose: customer override, site
override, master switch, rollout bucket. An unknown flag is off
with reason ``unknown_flag`` rather than an error -- a flag check
in a hot path must never crash the operation it gates.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from typing import Any

from frostline.db import fetch_all, fetch_one
from frostline.errors import DatabaseError, ValidationError
from frostline.flags_schema import require_flags_schema
from frostline.validation import require_code

__all__ = ["bucket_for", "clean_key", "evaluate", "evaluate_all"]

# Keys are typed in code and on command lines, so they are stored in
# one canonical shape: lowercase, starting with a letter, then
# letters, digits, '-', '_' or '.'.
_KEY_RE = re.compile(r"^[a-z][a-z0-9._-]{0,79}$")


def clean_key(key: object) -> str:
    """Validate a flag key and return its canonical lowercase form."""
    # ASCII as typed, not as folded (U+212A lowercases to "k").
    if (
        not isinstance(key, str)
        or not key.strip().isascii()
        or not _KEY_RE.match(key.strip().lower())
    ):
        raise ValidationError(
            "flag key must start with a letter and contain only lowercase "
            f"letters, digits, '.', '_' or '-' (at most 80 characters), got {key!r}"
        )
    return key.strip().lower()


# The flag/override row shapes, shared with the register and override
# writers in ``flags``/``flags_overrides`` so every reader sees the
# same columns.
_FLAG_SELECT = (
    "SELECT id, key, description, enabled, rollout_percent, "
    "created_at, created_by, updated_at, updated_by FROM feature_flags"
)
_OVERRIDE_SELECT = (
    "SELECT id, flag_id, subject_type, subject_code, enabled, "
    "created_at, created_by FROM feature_flag_overrides"
)


def _clean_bucket_subject(subject: object) -> str:
    if not isinstance(subject, str):
        raise ValidationError(f"subject must be text, got {subject!r}")
    cleaned = subject.strip()
    if not cleaned or len(cleaned) > 256 or any(ord(ch) < 32 for ch in cleaned):
        raise ValidationError("subject must be 1-256 printable characters")
    try:
        cleaned.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError("subject must be encodable text") from None
    return cleaned


def bucket_for(key: str, subject: str) -> int:
    """The deterministic rollout bucket (0-99) for one subject.

    Pure and stable: the same key and subject always land in the
    same bucket, in any process, so a subject's rollout membership
    changes only when the percent moves past its bucket.
    """
    cleaned = _clean_bucket_subject(subject)
    digest = hashlib.sha256(f"{clean_key(key)}:{cleaned}".encode()).digest()
    return int.from_bytes(digest[:8], "big") % 100


def _clean_subject(subject: str | None, *, field: str) -> str:
    if subject is None:
        return ""
    if not isinstance(subject, str):
        raise ValidationError(f"{field} must be text, got {subject!r}")
    return _clean_bucket_subject(subject) if subject.strip() else ""


def evaluate(
    conn: sqlite3.Connection,
    key: str,
    *,
    subject: str | None = None,
    site_code: str | None = None,
    customer_code: str | None = None,
) -> dict[str, Any]:
    """Judge one flag for one subject, with the reason it landed there.

    Precedence: customer override, site override, master switch,
    rollout bucket. An unknown flag is off (``unknown_flag``), never
    an error. The rollout subject defaults to the customer code,
    then the site code.
    """
    require_flags_schema(conn)
    cleaned_key = clean_key(key)
    cleaned_subject = _clean_subject(subject, field="subject")
    cleaned_site = require_code(site_code, field="site_code") if site_code is not None else ""
    cleaned_customer = (
        require_code(customer_code, field="customer_code") if customer_code is not None else ""
    )
    row = fetch_one(conn, f"{_FLAG_SELECT} WHERE key = ? COLLATE NOCASE", (cleaned_key,))
    if row is None:
        return {"key": cleaned_key, "enabled": False, "reason": "unknown_flag", "bucket": None}
    if (
        row["enabled"] not in (0, 1)
        or not isinstance(row["rollout_percent"], int)
        or not (0 <= row["rollout_percent"] <= 100)
    ):
        raise DatabaseError(f"corrupt feature flag row for {cleaned_key!r}")
    percent = int(row["rollout_percent"])
    overrides: dict[tuple[str, str], bool] = {}
    for override in fetch_all(conn, f"{_OVERRIDE_SELECT} WHERE flag_id = ?", (int(row["id"]),)):
        if override["enabled"] not in (0, 1) or str(override["subject_type"]) not in (
            "site",
            "customer",
        ):
            raise DatabaseError(f"corrupt feature flag override for {cleaned_key!r}")
        overrides[(str(override["subject_type"]), str(override["subject_code"]))] = bool(
            override["enabled"]
        )
    for subject_type, code in (("customer", cleaned_customer), ("site", cleaned_site)):
        if code and (subject_type, code) in overrides:
            forced = overrides[(subject_type, code)]
            return {
                "key": cleaned_key,
                "enabled": forced,
                "reason": f"{subject_type}_override_{'on' if forced else 'off'}",
                "bucket": None,
                "rollout_percent": percent,
            }
    if not bool(row["enabled"]):
        return {
            "key": cleaned_key,
            "enabled": False,
            "reason": "flag_disabled",
            "bucket": None,
            "rollout_percent": percent,
        }
    if percent >= 100:
        return {
            "key": cleaned_key,
            "enabled": True,
            "reason": "enabled",
            "bucket": None,
            "rollout_percent": percent,
        }
    bucket_subject = cleaned_subject or cleaned_customer or cleaned_site
    if not bucket_subject:
        return {
            "key": cleaned_key,
            "enabled": False,
            "reason": "rollout_no_subject",
            "bucket": None,
            "rollout_percent": percent,
        }
    bucket = bucket_for(cleaned_key, bucket_subject)
    inside = bucket < percent
    return {
        "key": cleaned_key,
        "enabled": inside,
        "reason": "rollout_in" if inside else "rollout_out",
        "bucket": bucket,
        "rollout_percent": percent,
        "subject": bucket_subject,
    }


def _stored_key(row: sqlite3.Row) -> str:
    try:
        return clean_key(str(row["key"]))
    except ValidationError:
        raise DatabaseError(f"corrupt feature flag key {row['key']!r}") from None


def evaluate_all(
    conn: sqlite3.Connection,
    *,
    subject: str | None = None,
    site_code: str | None = None,
    customer_code: str | None = None,
) -> list[dict[str, Any]]:
    """Every flag judged for one subject, by key."""
    require_flags_schema(conn)
    keys = [
        _stored_key(row) for row in fetch_all(conn, "SELECT key FROM feature_flags ORDER BY key")
    ]
    return [
        evaluate(
            conn,
            key,
            subject=subject,
            site_code=site_code,
            customer_code=customer_code,
        )
        for key in keys
    ]
