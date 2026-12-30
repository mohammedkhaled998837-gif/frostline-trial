"""Integration API keys: issue, verify, revoke, audit.

An API key lets an external system act on the warehouse without an
operator session. Keys are bearer credentials, so the rules are the
usual ones, enforced here rather than left to callers:

- The plaintext (``flk_`` plus 32 random bytes, urlsafe) is returned
  exactly once, from :func:`create_key`. Only its SHA-256 hash and a
  short identifying prefix are stored; listings never expose the
  hash, let alone the key.
- Each key is named (``wms-sync``) and carries a scope set drawn
  from ``read`` / ``write`` / ``admin``. The scopes are a hierarchy:
  ``admin`` implies ``write`` implies ``read``, so a key granted
  only ``admin`` may still read, and a ``read`` key may never write.
  An optional admin-chosen expiry bounds the key's life (the
  site-security-policy maximum validity is 3650 days; no expiry is
  invented when the admin states none); revocation ends it at
  once and is never undone -- issue a new key instead.
- :func:`verify_key` never raises for a bad key: an unknown,
  not-yet-valid, revoked, expired, or under-scoped presentation is a
  normal outcome, returned as ``ok: False`` with a machine-readable
  ``reason``. Malformed *arguments* (a non-string key, an unknown
  scope name, a naive timestamp) are still typed validation errors.
  The presented key is hashed and the stored hash compared in
  constant time, inside one ``BEGIN IMMEDIATE`` transaction so the
  usage counter and ``last_used_at`` stamp move together.
- Creation and revocation are audited (``api_key.created`` /
  ``api_key.revoked``). Verification is evidenced by the usage
  counter and ``last_used_at`` on the key row rather than the audit
  trail, which would otherwise fill with routine integration calls.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import timedelta
from typing import Any

from frostline import audit
from frostline.api_keys_schema import require_api_keys_schema
from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import ConflictError, DatabaseError, NotFoundError, ValidationError
from frostline.timeutil import clean_ts, format_ts, now_ts, parse_ts, planned_moment
from frostline.validation import (
    MAX_STORABLE_INT,
    actor_name,
    optional_text,
    require_choice,
    require_int_range,
    require_pagination,
    require_text,
    where_clause,
)

__all__ = [
    "KEY_PREFIX",
    "KEY_STATUSES",
    "SCOPES",
    "create_key",
    "expiring_keys",
    "get_key",
    "list_keys",
    "revoke_key",
    "verify_key",
]

SCOPES: tuple[str, ...] = ("read", "write", "admin")
KEY_STATUSES: tuple[str, ...] = ("active", "revoked")
KEY_PREFIX = "flk_"  # a public marker, not a secret

# Rank in the scope hierarchy: a grant satisfies any requirement at
# or below its rank.
_SCOPE_RANK = {scope: rank for rank, scope in enumerate(SCOPES, start=1)}
_PREFIX_LENGTH = 12
# Site security policy guardrail only: the admin chooses each
# key's expiry (or none); this ceiling refuses implausible spans.
_MAX_VALID_DAYS = 3650
_MAX_KEY_CHARS = 256
# Anything that looks like a presented key is scrubbed from free
# text operators type (names, revoke reasons): a pasted plaintext
# must not become a second copy in the database.
_KEY_LOOKALIKE = re.compile(r"flk_[A-Za-z0-9_-]{8,}")

# Metadata only: the hash is deliberately not selected here, so no
# listing or report path can leak it. Verification selects it
# explicitly, in the one place that needs it.
_ROW_SELECT = (
    "SELECT id, name, key_prefix, scopes, status, expires_at, "
    "last_used_at, usage_count, created_at, created_by, revoked_at, "
    "revoked_by, revoke_reason FROM api_keys"
)


def _scrub_key_text(text: str) -> str:
    return _KEY_LOOKALIKE.sub("flk_***", text)


def _clean_name(name: str) -> str:
    cleaned = require_text(name, field="name", max_length=80)
    if any(ord(char) < 32 or ord(char) == 127 for char in cleaned):
        raise ValidationError("name must not contain control characters")
    # Collapse internal spacing so "wms  sync" cannot evade the
    # unique-name rule that "wms sync" already claimed.
    return _scrub_key_text(" ".join(cleaned.split()))


def _clean_actor(actor: str | None) -> str:
    return _scrub_key_text(actor_name(actor))


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _clean_scopes(scopes: object) -> tuple[str, ...]:
    if isinstance(scopes, str) or not isinstance(scopes, (list, tuple)):
        raise ValidationError(
            f"scopes must be a list of scope names, got {scopes!r}; "
            f"choose from: {', '.join(SCOPES)}"
        )
    granted = {require_choice(scope, SCOPES, field="scope") for scope in scopes}
    if not granted:
        raise ValidationError(f"a key needs at least one scope; choose from: {', '.join(SCOPES)}")
    # Canonical hierarchy order, so stored rows read the same way
    # however the operator listed the scopes.
    return tuple(scope for scope in SCOPES if scope in granted)


def _clean_expiry(expires_at: str | None, valid_days: int | None, *, created: str) -> str:
    if expires_at is not None and valid_days is not None:
        raise ValidationError("pass either expires_at or valid_days, not both")
    if valid_days is not None:
        days = require_int_range(valid_days, field="valid_days", minimum=1, maximum=_MAX_VALID_DAYS)
        return format_ts(parse_ts(created) + timedelta(days=days))
    cleaned = planned_moment(expires_at, field="expires_at")
    if cleaned and cleaned <= created:
        raise ValidationError(
            f"expires_at {cleaned} is not after the creation time {created}; "
            "the key would be born expired"
        )
    return cleaned


def _moment(at: str | None) -> str:
    """An operator moment for judging a key: ``None`` means now."""
    return now_ts() if at is None else clean_ts(at, field="at")


def _canonical_stamp(value: object) -> bool:
    if not isinstance(value, str):
        return False
    if value == "":
        return True
    try:
        return format_ts(parse_ts(value)) == value
    except ValidationError:
        return False


def _validate_row(row: sqlite3.Row) -> None:
    """Fail closed on a corrupt key row instead of judging it leniently.

    A row the service did not write (hand-edited, badly imported)
    must not grant access by accident: unknown scope spellings, a
    non-canonical expiry that sorts after every real moment, or a
    revocation stamp without the status flip are database errors,
    not keys to honour.
    """
    scopes = str(row["scopes"]).split(",")
    canonical = [scope for scope in SCOPES if scope in scopes]
    problems = (
        str(row["status"]) not in KEY_STATUSES
        or not scopes
        or canonical != scopes
        or not str(row["name"]).strip()
        or re.fullmatch(r"flk_[A-Za-z0-9_-]{8}", str(row["key_prefix"])) is None
        or not isinstance(row["usage_count"], int)
        or int(row["usage_count"]) < 0
        or str(row["created_at"]) == ""
        or not all(
            _canonical_stamp(row[field])
            for field in ("created_at", "expires_at", "last_used_at", "revoked_at")
        )
        or (str(row["status"]) == "revoked") != bool(row["revoked_at"])
        or (str(row["status"]) == "active" and bool(row["revoked_by"] or row["revoke_reason"]))
    )
    if problems:
        raise DatabaseError(f"api key row {row['id']} is incoherent; refusing to judge it")


def _present(row: sqlite3.Row, *, at: str) -> dict[str, Any]:
    """A key row as operators see it: metadata, never secrets."""
    _validate_row(row)
    expires_at = str(row["expires_at"])
    return {
        "id": int(row["id"]),
        "name": str(row["name"]),
        "key_prefix": str(row["key_prefix"]),
        "scopes": str(row["scopes"]).split(","),
        "status": str(row["status"]),
        "expired": bool(expires_at) and expires_at <= at,
        "expires_at": expires_at,
        "last_used_at": str(row["last_used_at"]),
        "usage_count": int(row["usage_count"]),
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
        "revoked_at": str(row["revoked_at"]),
        "revoked_by": str(row["revoked_by"]),
        "revoke_reason": str(row["revoke_reason"]),
    }


def _key_row(conn: sqlite3.Connection, key_id: int) -> sqlite3.Row:
    if isinstance(key_id, bool) or not isinstance(key_id, int) or key_id <= 0:
        raise ValidationError(f"api key id must be a positive whole number, got {key_id!r}")
    if key_id > MAX_STORABLE_INT:
        raise ValidationError(f"api key id is implausibly large, got {key_id}")
    row = fetch_one(conn, f"{_ROW_SELECT} WHERE id = ?", (key_id,))
    if row is None:
        raise NotFoundError("api key", key_id)
    return row


def create_key(
    conn: sqlite3.Connection,
    name: str,
    *,
    scopes: tuple[str, ...] | list[str] = ("read",),
    expires_at: str | None = None,
    valid_days: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Issue a key for an integration; the plaintext is shown once, here.

    The returned record carries ``api_key`` (the only time it exists
    outside the integration's hands) alongside the stored metadata.
    Names are unique case-insensitively and never recycled, so a
    name that was ever used -- even by a revoked key -- conflicts.
    """
    require_api_keys_schema(conn)
    cleaned_name = _clean_name(name)
    cleaned_actor = _clean_actor(actor)
    cleaned_scopes = _clean_scopes(scopes)
    created = now_ts()
    expiry = _clean_expiry(expires_at, valid_days, created=created)
    plaintext = KEY_PREFIX + secrets.token_urlsafe(32)
    with transaction(conn):
        clash = fetch_one(
            conn, "SELECT id FROM api_keys WHERE name = ? COLLATE NOCASE", (cleaned_name,)
        )
        if clash is not None:
            raise ConflictError(
                f"an api key named {cleaned_name!r} already exists; "
                "names are never recycled, choose another"
            )
        cursor = conn.execute(
            "INSERT INTO api_keys (name, key_prefix, key_hash, scopes, "
            "expires_at, created_at, created_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned_name,
                plaintext[:_PREFIX_LENGTH],
                _hash_key(plaintext),
                ",".join(cleaned_scopes),
                expiry,
                created,
                cleaned_actor,
            ),
        )
        key_id = int(cursor.lastrowid or 0)
        audit.record(
            conn,
            actor=cleaned_actor,
            action="api_key.created",
            entity="api_key",
            entity_id=key_id,
            detail={
                "name": cleaned_name,
                "scopes": list(cleaned_scopes),
                "expires_at": expiry,
            },
        )
        row = _key_row(conn, key_id)
    result = _present(row, at=created)
    result["api_key"] = plaintext
    return result


def get_key(conn: sqlite3.Connection, key_id: int) -> dict[str, Any]:
    """One key's metadata (never the hash or plaintext)."""
    require_api_keys_schema(conn)
    return _present(_key_row(conn, key_id), at=now_ts())


def list_keys(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Keys newest first, optionally only active or only revoked."""
    require_api_keys_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(require_choice(status, KEY_STATUSES, field="status"))
    rows = fetch_all(
        conn,
        f"{_ROW_SELECT} {where_clause(clauses)} ORDER BY id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    at = now_ts()
    return [_present(row, at=at) for row in rows]


def revoke_key(
    conn: sqlite3.Connection,
    key_id: int,
    *,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Revoke a key; revoking an already-revoked key is a no-op."""
    require_api_keys_schema(conn)
    cleaned_reason = _scrub_key_text(optional_text(reason, field="reason", max_length=500))
    cleaned_actor = _clean_actor(actor)
    with transaction(conn):
        row = _key_row(conn, key_id)
        _validate_row(row)
        if str(row["status"]) != "revoked":
            conn.execute(
                "UPDATE api_keys SET status = 'revoked', revoked_at = ?, "
                "revoked_by = ?, revoke_reason = ? WHERE id = ? AND status = 'active'",
                (now_ts(), cleaned_actor, cleaned_reason, key_id),
            )
            audit.record(
                conn,
                actor=cleaned_actor,
                action="api_key.revoked",
                entity="api_key",
                entity_id=key_id,
                detail={"name": str(row["name"]), "reason": cleaned_reason},
            )
            row = _key_row(conn, key_id)
    return _present(row, at=now_ts())


def expiring_keys(
    conn: sqlite3.Connection, *, within_days: int = 30, at: str | None = None
) -> dict[str, Any]:
    """Active keys expired already or expiring within the window.

    The chase list for rotating integration keys before they lapse:
    already-expired keys still marked active come first, then the
    soonest expiry. Keys with no expiry never appear.
    """
    require_api_keys_schema(conn)
    days = require_int_range(within_days, field="within_days", minimum=0, maximum=_MAX_VALID_DAYS)
    moment = _moment(at)
    horizon = format_ts(parse_ts(moment) + timedelta(days=days))
    rows = fetch_all(
        conn,
        f"{_ROW_SELECT} WHERE status = 'active' AND expires_at <> '' "
        "AND expires_at <= ? ORDER BY expires_at, id",
        (horizon,),
    )
    keys = [_present(row, at=moment) for row in rows]
    return {
        "at": moment,
        "within_days": days,
        "expiring_count": len(keys),
        "expired_count": sum(1 for key in keys if key["expired"]),
        "keys": keys,
    }


def _denial_reason(row: sqlite3.Row, *, moment: str, scope: str, scopes: list[str]) -> str:
    """Why a known key is turned away, or "" when it may proceed."""
    granted_rank = max((_SCOPE_RANK.get(granted, 0) for granted in scopes), default=0)
    checks = (
        (moment < str(row["created_at"]), "not_yet_valid"),
        (str(row["status"]) == "revoked", "revoked"),
        (bool(row["expires_at"]) and str(row["expires_at"]) <= moment, "expired"),
        (granted_rank < _SCOPE_RANK[scope], "scope_not_granted"),
    )
    return next((reason for failed, reason in checks if failed), "")


def verify_key(
    conn: sqlite3.Connection,
    key: str,
    *,
    scope: str = "read",
    at: str | None = None,
) -> dict[str, Any]:
    """Judge one presented key for one scope.

    Returns ``ok`` plus, on denial, a ``reason`` of ``unknown_key`` /
    ``not_yet_valid`` / ``revoked`` / ``expired`` /
    ``scope_not_granted``. The scope hierarchy applies: an ``admin``
    key satisfies ``write`` and ``read`` requirements. A granted
    verification increments ``usage_count`` and stamps
    ``last_used_at`` (never backwards); denied presentations change
    neither.
    """
    require_api_keys_schema(conn)
    if not isinstance(key, str) or not key.strip():
        raise ValidationError("key must be the non-empty key text")
    if len(key.strip()) > _MAX_KEY_CHARS:
        raise ValidationError(f"key must be at most {_MAX_KEY_CHARS} characters")
    cleaned_scope = require_choice(scope, SCOPES, field="scope")
    moment = _moment(at)
    digest = _hash_key(key.strip())
    with transaction(conn):
        row = fetch_one(
            conn,
            f"{_ROW_SELECT.replace('scopes,', 'scopes, key_hash,')} WHERE key_hash = ?",
            (digest,),
        )
        if row is None or not hmac.compare_digest(str(row["key_hash"]), digest):
            return {"ok": False, "reason": "unknown_key", "scope": cleaned_scope}
        _validate_row(row)
        if str(row["key_prefix"]) != key.strip()[:_PREFIX_LENGTH]:
            raise DatabaseError(f"api key row {row['id']} is incoherent; refusing to judge it")
        key_id = int(row["id"])
        scopes = str(row["scopes"]).split(",")
        denial = _denial_reason(row, moment=moment, scope=cleaned_scope, scopes=scopes)
        if denial:
            return {
                "ok": False,
                "reason": denial,
                "scope": cleaned_scope,
                "key_id": key_id,
                "name": str(row["name"]),
                "scopes": scopes,
                "usage_count": int(row["usage_count"]),
            }
        conn.execute(
            "UPDATE api_keys SET usage_count = usage_count + 1, "
            "last_used_at = MAX(last_used_at, ?) WHERE id = ?",
            (moment, key_id),
        )
        return {
            "ok": True,
            "reason": "",
            "scope": cleaned_scope,
            "key_id": key_id,
            "name": str(row["name"]),
            "scopes": scopes,
            "usage_count": int(row["usage_count"]) + 1,
        }
