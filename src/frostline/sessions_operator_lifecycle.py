"""Operator account lifecycle: disable, enable, roles, unlock.

Split seam from :mod:`frostline.sessions_accounts`, which
re-exports everything here. Every mutation is audited as
``operator.*`` inside one ``BEGIN IMMEDIATE`` transaction, and
disabling revokes every live session; the last active admin can
be neither disabled nor demoted.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_one, transaction
from frostline.errors import StateError
from frostline.sessions_common import (
    ROLES,
    clean_actor,
    clean_username,
    operator_row,
    present_operator,
    revoke_all_sessions,
    scrub_token_text,
)
from frostline.sessions_schema import require_sessions_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_choice


def _require_not_last_admin(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    """Refuse to strand the warehouse with no active admin."""
    if str(row["role"]) != "admin" or str(row["status"]) != "active":
        return
    others = fetch_one(
        conn,
        "SELECT COUNT(*) AS n FROM operators "
        "WHERE role = 'admin' AND status = 'active' AND id <> ?",
        (int(row["id"]),),
    )
    if others is None or int(others["n"]) == 0:
        raise StateError(
            f"operator {str(row['username'])!r} is the last active admin; "
            "promote another admin first"
        )


def disable_operator(
    conn: sqlite3.Connection, username: str, *, reason: str = "", actor: str | None = None
) -> dict[str, Any]:
    """Disable an account and revoke every live session it holds."""
    require_sessions_schema(conn)
    cleaned = clean_username(username)
    cleaned_reason = scrub_token_text(optional_text(reason, field="reason", max_length=500))
    at = now_ts()
    with transaction(conn):
        row = operator_row(conn, cleaned)
        if str(row["status"]) != "disabled":
            _require_not_last_admin(conn, row)
            conn.execute(
                "UPDATE operators SET status = 'disabled', disabled_at = ?, "
                "disabled_by = ?, disable_reason = ? WHERE id = ? AND status = 'active'",
                (at, clean_actor(actor), cleaned_reason, int(row["id"])),
            )
            revoked = revoke_all_sessions(
                conn, int(row["id"]), at=at, by=clean_actor(actor), reason="operator disabled"
            )
            audit.record(
                conn,
                clean_actor(actor),
                "operator.disabled",
                "operator",
                cleaned,
                {"reason": cleaned_reason, "sessions_revoked": revoked},
            )
            row = operator_row(conn, cleaned)
    return present_operator(row, at=at)


def enable_operator(
    conn: sqlite3.Connection, username: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Re-enable a disabled account (old sessions stay revoked)."""
    require_sessions_schema(conn)
    cleaned = clean_username(username)
    at = now_ts()
    with transaction(conn):
        row = operator_row(conn, cleaned)
        if str(row["status"]) != "active":
            conn.execute(
                "UPDATE operators SET status = 'active', disabled_at = '', "
                "disabled_by = '', disable_reason = '', failed_attempts = 0, "
                "locked_until = '' WHERE id = ? AND status = 'disabled'",
                (int(row["id"]),),
            )
            audit.record(conn, clean_actor(actor), "operator.enabled", "operator", cleaned, {})
            row = operator_row(conn, cleaned)
    return present_operator(row, at=at)


def set_role(
    conn: sqlite3.Connection, username: str, role: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Change an operator's role; live sessions judge the new role."""
    require_sessions_schema(conn)
    cleaned = clean_username(username)
    cleaned_role = require_choice(role, ROLES, field="role")
    with transaction(conn):
        row = operator_row(conn, cleaned)
        if str(row["role"]) != cleaned_role:
            if cleaned_role != "admin":
                _require_not_last_admin(conn, row)
            conn.execute(
                "UPDATE operators SET role = ? WHERE id = ?", (cleaned_role, int(row["id"]))
            )
            audit.record(
                conn,
                clean_actor(actor),
                "operator.role_changed",
                "operator",
                cleaned,
                {"from": str(row["role"]), "to": cleaned_role},
            )
            row = operator_row(conn, cleaned)
    return present_operator(row, at=now_ts())


def unlock_operator(
    conn: sqlite3.Connection, username: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Clear a lockout and the failure count behind it."""
    require_sessions_schema(conn)
    cleaned = clean_username(username)
    with transaction(conn):
        row = operator_row(conn, cleaned)
        if int(row["failed_attempts"]) or str(row["locked_until"]):
            conn.execute(
                "UPDATE operators SET failed_attempts = 0, locked_until = '' WHERE id = ?",
                (int(row["id"]),),
            )
            audit.record(conn, clean_actor(actor), "operator.unlocked", "operator", cleaned, {})
            row = operator_row(conn, cleaned)
    return present_operator(row, at=now_ts())
