"""Password login for operator accounts.

Split seam from :mod:`frostline.sessions` (the unified service
crossed the size cap), which re-exports :func:`login` here and
keeps the security rules in its module docstring: bad credentials
are normal outcomes, five consecutive failures lock the account
(site security policy), the session lifetime is stated by the
operator at login with no built-in default,
every presentation lands in the ``login_attempts`` audit, and a
successful login issues a session token shown exactly once.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from datetime import timedelta
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import DatabaseError, ValidationError
from frostline.sessions_common import (
    DUMMY_HASH,
    MAX_SESSION_HOURS,
    PREFIX_LENGTH,
    ROLES,
    SESSION_TOKEN_PREFIX,
    clean_username,
    moment,
    operator_row_with_hash,
    password_matches,
    record_password_failure,
    require_password_text,
)
from frostline.sessions_schema import require_sessions_schema
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import require_int_range

__all__ = ["login"]

# Re-exported through frostline.sessions for existing importers.
_audit = audit.entity_recorder("operator", "operator")


def _log_attempt(
    conn: sqlite3.Connection,
    *,
    operator_id: int | None,
    username: str,
    outcome: str,
    reason: str,
    at: str,
) -> None:
    conn.execute(
        "INSERT INTO login_attempts (operator_id, username, outcome, reason, attempted_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (operator_id, username, outcome, reason, at),
    )


def _deny_login(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    username: str,
    denial: str,
    at: str,
) -> dict[str, Any]:
    """Record one denied login, feeding the lockout on bad passwords."""
    operator_id = int(row["id"])
    locked_until = str(row["locked_until"])
    locked_now = ""
    if denial == "bad_password":
        locked_now = record_password_failure(conn, row, username=username, at=at)
    _log_attempt(
        conn, operator_id=operator_id, username=username, outcome="denied", reason=denial, at=at
    )
    return {
        "ok": False,
        "reason": denial,
        "username": username,
        "locked_until": locked_now or locked_until,
    }


def login(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    *,
    valid_hours: int,
    at: str | None = None,
) -> dict[str, Any]:
    """Judge one password presentation; issue a session on success.

    ``valid_hours`` is the session lifetime the operator states at
    login, per the site's security policy; there is no default, and
    the site-policy maximum is ``MAX_SESSION_HOURS``. Returns
    ``ok`` plus, on denial, a ``reason`` of ``unknown_user`` /
    ``bad_password`` / ``disabled`` / ``locked``. On success the
    record carries ``session_token`` (shown once, here), its
    expiry, and the operator's identity and role.
    """
    require_sessions_schema(conn)
    cleaned = clean_username(username)
    presented = require_password_text(password)
    hours = require_int_range(
        valid_hours, field="valid_hours", minimum=1, maximum=MAX_SESSION_HOURS
    )
    moment_at = moment(at)
    with transaction(conn):
        row = operator_row_with_hash(conn, cleaned)
        if row is None:
            password_matches(presented, DUMMY_HASH)  # equalise timing
            _log_attempt(
                conn,
                operator_id=None,
                username=cleaned,
                outcome="denied",
                reason="unknown_user",
                at=moment_at,
            )
            return {"ok": False, "reason": "unknown_user", "username": cleaned}
        if str(row["role"]) not in ROLES:
            raise DatabaseError(f"corrupt operator row for {cleaned!r}: unknown role")
        # No backdating before the account/current password: such a
        # session would survive the change meant to revoke it.
        stamps = (str(row["created_at"]), str(row["password_changed_at"]))
        if any(stamp and moment_at < stamp for stamp in stamps):
            raise ValidationError(f"at {moment_at} is before the current password was set")
        locked_until = str(row["locked_until"])
        if locked_until and locked_until <= moment_at:
            # The lock has lifted: the failure count starts over.
            conn.execute(
                "UPDATE operators SET failed_attempts = 0, locked_until = '' WHERE id = ?",
                (int(row["id"]),),
            )
            refreshed = operator_row_with_hash(conn, cleaned)
            if refreshed is None:
                raise DatabaseError(f"corrupt operator row for {cleaned!r}: vanished")
            row = refreshed
            locked_until = ""
        denial = ""
        if str(row["status"]) != "active":
            denial = "disabled"
        elif locked_until and locked_until > moment_at:
            denial = "locked"
        elif not password_matches(presented, str(row["password_hash"])):
            denial = "bad_password"
        if denial:
            return _deny_login(conn, row, username=cleaned, denial=denial, at=moment_at)
        token = SESSION_TOKEN_PREFIX + secrets.token_urlsafe(32)
        expires = format_ts(parse_ts(moment_at) + timedelta(hours=hours))
        cursor = conn.execute(
            "INSERT INTO operator_sessions (operator_id, token_prefix, token_hash, "
            "created_at, expires_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                int(row["id"]),
                token[:PREFIX_LENGTH],
                hashlib.sha256(token.encode("utf-8")).hexdigest(),
                moment_at,
                expires,
                moment_at,
            ),
        )
        conn.execute(
            "UPDATE operators SET failed_attempts = 0, locked_until = '', "
            "last_login_at = MAX(last_login_at, ?) WHERE id = ?",
            (moment_at, int(row["id"])),
        )
        _log_attempt(
            conn,
            operator_id=int(row["id"]),
            username=cleaned,
            outcome="success",
            reason="",
            at=moment_at,
        )
        return {
            "ok": True,
            "reason": "",
            "username": cleaned,
            "display_name": str(row["display_name"]),
            "role": str(row["role"]),
            "session_id": int(cursor.lastrowid or 0),
            "session_token": token,
            "expires_at": expires,
        }
