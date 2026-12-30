"""Operator password changes and admin resets.

Split seam from :mod:`frostline.sessions_accounts`, which
re-exports everything here. Storing a new digest clears any
lockout and revokes every live session, audited as ``operator.*``
inside one ``BEGIN IMMEDIATE`` transaction; a wrong current
password on the self-service path feeds the same lockout counter
as a failed login.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.sessions_common import (
    clean_actor,
    clean_password,
    clean_username,
    hash_password,
    operator_row,
    operator_row_with_hash,
    password_matches,
    present_operator,
    record_password_failure,
    require_password_text,
    revoke_all_sessions,
)
from frostline.sessions_schema import require_sessions_schema
from frostline.timeutil import now_ts


def _set_password(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    password: str,
    *,
    at: str,
    actor: str | None,
    action: str,
) -> int:
    """Store a new digest, clear lockout, revoke sessions; audited."""
    conn.execute(
        "UPDATE operators SET password_hash = ?, password_changed_at = ?, "
        "failed_attempts = 0, locked_until = '' WHERE id = ?",
        (hash_password(password), at, int(row["id"])),
    )
    revoked = revoke_all_sessions(
        conn, int(row["id"]), at=at, by=clean_actor(actor), reason="password changed"
    )
    audit.record(
        conn,
        clean_actor(actor),
        action,
        "operator",
        str(row["username"]),
        {"sessions_revoked": revoked},
    )
    return revoked


def change_password(
    conn: sqlite3.Connection, username: str, current_password: str, new_password: str
) -> dict[str, Any]:
    """Self-service password change; proves the current password first.

    A wrong current password is a ``StateError`` and feeds the same
    lockout counter as a failed login -- otherwise this path would
    be an unlimited guessing oracle that bypasses the lock. A
    locked account cannot rotate until the lock lifts or an admin
    resets it. Every live session is revoked, including the
    caller's.
    """
    require_sessions_schema(conn)
    cleaned = clean_username(username)
    presented = require_password_text(current_password, field="current_password")
    cleaned_new = clean_password(new_password, field="new_password")
    at = now_ts()
    refusal = ""
    revoked = 0
    result: dict[str, Any] = {}
    with transaction(conn):
        row = operator_row_with_hash(conn, cleaned)
        if row is None:
            raise NotFoundError("operator", cleaned)
        if str(row["status"]) != "active":
            raise StateError(f"operator {cleaned!r} is disabled")
        locked_until = str(row["locked_until"])
        if locked_until and locked_until > at:
            refusal = f"operator {cleaned!r} is locked until {locked_until}"
        elif not password_matches(presented, str(row["password_hash"])):
            record_password_failure(conn, row, username=cleaned, at=at)
            refusal = "current password does not match"
        elif presented == cleaned_new:
            raise ValidationError("new_password must differ from the current password")
        else:
            revoked = _set_password(
                conn, row, cleaned_new, at=at, actor=cleaned, action="operator.password_changed"
            )
            result = present_operator(operator_row(conn, cleaned), at=at)
    if refusal:
        # Raised after the transaction commits, so the failure
        # counter and any lock it triggered actually persist.
        raise StateError(refusal)
    result["sessions_revoked"] = revoked
    return result


def reset_password(
    conn: sqlite3.Connection, username: str, new_password: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Admin password reset: new digest, lockout cleared, sessions revoked."""
    require_sessions_schema(conn)
    cleaned = clean_username(username)
    cleaned_new = clean_password(new_password, field="new_password")
    at = now_ts()
    with transaction(conn):
        row = operator_row(conn, cleaned)
        revoked = _set_password(
            conn, row, cleaned_new, at=at, actor=actor, action="operator.password_reset"
        )
        result = present_operator(operator_row(conn, cleaned), at=at)
    result["sessions_revoked"] = revoked
    return result
