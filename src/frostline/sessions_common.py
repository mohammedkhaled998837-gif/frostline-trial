"""Shared constants and helpers for operator accounts and sessions.

Split seam: the unified service crossed the 500-line cap, so the
vocabularies, credential cleaning/hashing, row presentation, and
the revoke-all helper live here; account administration is in
:mod:`frostline.sessions_accounts` and login/session judgement in
:mod:`frostline.sessions`, which re-exports the public surface.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import timedelta
from typing import Any

from frostline import audit
from frostline.db import fetch_one
from frostline.errors import DatabaseError, NotFoundError, ValidationError
from frostline.timeutil import clean_ts, format_ts, now_ts, parse_ts
from frostline.validation import actor_name

ROLES: tuple[str, ...] = ("viewer", "operator", "admin")
OPERATOR_STATUSES: tuple[str, ...] = ("active", "disabled")
SESSION_STATUSES: tuple[str, ...] = ("active", "revoked")
SESSION_TOKEN_PREFIX = "fls_"  # noqa: S105 - a public marker, not a secret
# Site security policy guardrails: no law or standard sets these
# numbers, so they are Frostline's stated site policy, not a
# compliance claim. There is no runtime setting for them; changing
# one is a deliberate code change under review, never a silent
# weakening at the point of use. The session lifetime itself is
# not fixed here: the operator states it at each login, up to
# MAX_SESSION_HOURS.
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15

ROLE_RANK = {role: rank for rank, role in enumerate(ROLES, start=1)}
_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
_TOKEN_LOOKALIKE = re.compile(r"fls_[A-Za-z0-9_-]{8,}")
PREFIX_LENGTH = 12
MAX_TOKEN_CHARS = 256
MIN_PASSWORD_CHARS = 10
MAX_PASSWORD_CHARS = 256
PBKDF2_ITERATIONS = 600_000
MAX_SESSION_HOURS = 720
# A well-formed digest of a password nobody has, so unknown-user
# logins pay the same PBKDF2 cost as real ones.
DUMMY_HASH = (
    "pbkdf2_sha256$600000$AAAAAAAAAAAAAAAAAAAAAA==$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
)

# Metadata only: the password hash is deliberately not selected, so
# no listing or report path can leak it. Login selects it explicitly.
OPERATOR_SELECT = (
    "SELECT id, username, display_name, role, status, failed_attempts, "
    "locked_until, last_login_at, password_changed_at, created_at, "
    "created_by, disabled_at, disabled_by, disable_reason FROM operators"
)
SESSION_SELECT = (
    "SELECT s.id, s.operator_id, o.username, o.role, s.token_prefix, "
    "s.status, s.created_at, s.expires_at, s.last_seen_at, s.revoked_at, "
    "s.revoked_by, s.revoke_reason FROM operator_sessions s "
    "JOIN operators o ON o.id = s.operator_id"
)


def scrub_token_text(text: str) -> str:
    """Blank anything that looks like a session token in free text."""
    return _TOKEN_LOOKALIKE.sub("fls_***", text)


def clean_actor(actor: str | None) -> str:
    """The audit actor name, with any pasted session token blanked."""
    return actor_name(scrub_token_text(actor) if isinstance(actor, str) else actor)


def clean_username(value: object) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"username must be text, got {value!r}")
    # ASCII as typed, not as folded: U+212A lowercases to "k" and
    # must not become the same account as the ASCII spelling.
    if not value.strip().isascii():
        raise ValidationError(
            "username must be 3-64 characters of lower-case letters, digits, "
            f"'.', '_' or '-', starting with a letter or digit, got {value!r}"
        )
    cleaned = value.strip().lower()
    if not _USERNAME_RE.match(cleaned):
        raise ValidationError(
            "username must be 3-64 characters of lower-case letters, digits, "
            f"'.', '_' or '-', starting with a letter or digit, got {value!r}"
        )
    return cleaned


def _require_encodable(value: str, *, field: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError(f"{field} must be encodable text") from None


def clean_password(value: object, *, field: str = "password") -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text")
    _require_encodable(value, field=field)
    if len(value) < MIN_PASSWORD_CHARS:
        raise ValidationError(
            f"{field} must be at least {MIN_PASSWORD_CHARS} characters (site security policy)"
        )
    if len(value) > MAX_PASSWORD_CHARS:
        raise ValidationError(
            f"{field} must be at most {MAX_PASSWORD_CHARS} characters (site security policy)"
        )
    return value


def require_password_text(value: object, *, field: str = "password") -> str:
    """A presented password: text within bounds, whatever its length."""
    if not isinstance(value, str) or len(value) > MAX_PASSWORD_CHARS:
        raise ValidationError(f"{field} must be text")
    _require_encodable(value, field=field)
    return value


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return "$".join(
        (
            "pbkdf2_sha256",
            str(PBKDF2_ITERATIONS),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(digest).decode("ascii"),
        )
    )


def password_matches(password: str, stored: str) -> bool:
    """Constant-time PBKDF2 check; a malformed stored hash never matches."""
    try:
        scheme, iterations, salt_b64, digest_b64 = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64, validate=True)
        expected = base64.b64decode(digest_b64, validate=True)
        rounds = int(iterations)
    except (ValueError, TypeError):
        return False
    if rounds <= 0 or rounds > 10_000_000 or not salt or not expected:
        return False
    try:
        encoded = password.encode("utf-8")
    except UnicodeEncodeError:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", encoded, salt, rounds)
    return hmac.compare_digest(candidate, expected)


def moment(at: str | None) -> str:
    """An operator moment for judging a login: ``None`` means now."""
    return now_ts() if at is None else clean_ts(at, field="at")


def present_operator(row: sqlite3.Row, *, at: str) -> dict[str, Any]:
    locked_until = str(row["locked_until"])
    return {
        "id": int(row["id"]),
        "username": str(row["username"]),
        "display_name": str(row["display_name"]),
        "role": str(row["role"]),
        "status": str(row["status"]),
        "failed_attempts": int(row["failed_attempts"]),
        "locked": bool(locked_until) and locked_until > at,
        "locked_until": locked_until,
        "last_login_at": str(row["last_login_at"]),
        "password_changed_at": str(row["password_changed_at"]),
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
        "disabled_at": str(row["disabled_at"]),
        "disabled_by": str(row["disabled_by"]),
        "disable_reason": str(row["disable_reason"]),
    }


def present_session(row: sqlite3.Row, *, at: str) -> dict[str, Any]:
    expires_at = str(row["expires_at"])
    return {
        "id": int(row["id"]),
        "operator_id": int(row["operator_id"]),
        "username": str(row["username"]),
        "role": str(row["role"]),
        "token_prefix": str(row["token_prefix"]),
        "status": str(row["status"]),
        "expired": expires_at <= at,
        "created_at": str(row["created_at"]),
        "expires_at": expires_at,
        "last_seen_at": str(row["last_seen_at"]),
        "revoked_at": str(row["revoked_at"]),
        "revoked_by": str(row["revoked_by"]),
        "revoke_reason": str(row["revoke_reason"]),
    }


def operator_row(conn: sqlite3.Connection, username: str) -> sqlite3.Row:
    row = fetch_one(conn, f"{OPERATOR_SELECT} WHERE username = ?", (username,))
    if row is None:
        raise NotFoundError("operator", username)
    return row


def operator_row_with_hash(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    """One operator row including the digest, for password judgement only.

    The one select that carries ``password_hash``: login and the
    self-service password change judge a presented password
    against it, and no listing or report path may use this.
    """
    select = OPERATOR_SELECT.replace("failed_attempts,", "failed_attempts, password_hash,")
    return fetch_one(conn, f"{select} WHERE username = ?", (username,))


def record_password_failure(
    conn: sqlite3.Connection, row: sqlite3.Row, *, username: str, at: str
) -> str:
    """Feed the lockout counter for one wrong password; return the lock.

    Shared by login and the self-service password change, so
    neither path is a guessing oracle around the other: the
    counter increments, the fifth consecutive failure locks the
    account, and the lock lands in the audit trail. Returns the
    new ``locked_until``, or ``""`` when the account stays open.
    The caller owns the transaction, so the counter persists
    even when the refusal is raised after it commits.
    """
    failures = int(row["failed_attempts"]) + 1
    locked_until = ""
    if failures >= MAX_FAILED_ATTEMPTS:
        locked_until = format_ts(parse_ts(at) + timedelta(minutes=LOCKOUT_MINUTES))
    conn.execute(
        "UPDATE operators SET failed_attempts = ?, locked_until = ? WHERE id = ?",
        (failures, locked_until, int(row["id"])),
    )
    if locked_until:
        detail = {"failed_attempts": failures, "locked_until": locked_until}
        audit.record(conn, username, "operator.locked", "operator", username, detail)
    return locked_until


def revoke_all_sessions(
    conn: sqlite3.Connection, operator_id: int, *, at: str, by: str, reason: str
) -> int:
    cursor = conn.execute(
        "UPDATE operator_sessions SET status = 'revoked', revoked_at = ?, "
        "revoked_by = ?, revoke_reason = ? WHERE operator_id = ? AND status = 'active'",
        (at, by, reason, operator_id),
    )
    return int(cursor.rowcount)


def require_sound_session(row: sqlite3.Row) -> None:
    """Fail closed on a corrupt session/operator row, never grant."""
    sound = (
        str(row["status"]) in SESSION_STATUSES
        and str(row["role"]) in ROLES
        and str(row["expires_at"]) > str(row["created_at"])
    )
    if not sound:
        raise DatabaseError(f"corrupt operator session row {int(row['id'])}")
