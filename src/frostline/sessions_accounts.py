"""Operator account administration: create, disable, roles, passwords.

Split seam from :mod:`frostline.sessions` (the unified service
crossed the 500-line cap); login and session judgement stay there,
which re-exports everything here. Password changes and resets
live in :mod:`frostline.sessions_passwords`, and the account
lifecycle (disable, enable, roles, unlock) in
:mod:`frostline.sessions_operator_lifecycle`, both re-exported
below. Every mutation is audited as ``operator.*`` inside one
``BEGIN IMMEDIATE`` transaction, and disabling or changing a
password revokes every live session.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_one, transaction
from frostline.errors import ConflictError
from frostline.sessions_common import (
    OPERATOR_SELECT,
    OPERATOR_STATUSES,
    ROLES,
    clean_actor,
    clean_password,
    clean_username,
    hash_password,
    operator_row,
    present_operator,
    scrub_token_text,
)
from frostline.sessions_schema import require_sessions_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    choice_clause,
    optional_text,
    paged_select,
    require_choice,
    require_pagination,
)


def create_operator(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    *,
    role: str = "operator",
    display_name: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Create an operator account; usernames are never recycled."""
    require_sessions_schema(conn)
    cleaned = clean_username(username)
    cleaned_role = require_choice(role, ROLES, field="role")
    cleaned_display = scrub_token_text(
        optional_text(display_name, field="display_name", max_length=120)
    )
    digest = hash_password(clean_password(password))
    created = now_ts()
    with transaction(conn):
        clash = fetch_one(
            conn, "SELECT id FROM operators WHERE username = ? COLLATE NOCASE", (cleaned,)
        )
        if clash is not None:
            raise ConflictError(
                f"an operator named {cleaned!r} already exists; "
                "usernames are never recycled, choose another"
            )
        conn.execute(
            "INSERT INTO operators (username, display_name, role, password_hash, "
            "password_changed_at, created_at, created_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cleaned, cleaned_display, cleaned_role, digest, created, created, clean_actor(actor)),
        )
        audit.record(
            conn,
            clean_actor(actor),
            "operator.created",
            "operator",
            cleaned,
            {"role": cleaned_role},
        )
        row = operator_row(conn, cleaned)
    return present_operator(row, at=created)


def get_operator(conn: sqlite3.Connection, username: str) -> dict[str, Any]:
    """One operator's metadata (never the password hash)."""
    require_sessions_schema(conn)
    return present_operator(operator_row(conn, clean_username(username)), at=now_ts())


def list_operators(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    role: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Operators by username, optionally filtered by status or role."""
    require_sessions_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    choice_clause(clauses, params, "status", status, OPERATOR_STATUSES, field="status")
    choice_clause(clauses, params, "role", role, ROLES, field="role")
    rows = paged_select(
        conn, OPERATOR_SELECT, clauses, params, order_by="username", limit=limit, offset=offset
    )
    at = now_ts()
    return [present_operator(row, at=at) for row in rows]


# Account lifecycle lives in ``sessions_operator_lifecycle``
# (split for size); re-exported here so callers see one module.
from frostline.sessions_operator_lifecycle import (  # noqa: E402
    _require_not_last_admin as _require_not_last_admin,  # noqa: PLC0414
)
from frostline.sessions_operator_lifecycle import disable_operator as disable_operator  # noqa: E402, PLC0414
from frostline.sessions_operator_lifecycle import enable_operator as enable_operator  # noqa: E402, PLC0414
from frostline.sessions_operator_lifecycle import set_role as set_role  # noqa: E402, PLC0414
from frostline.sessions_operator_lifecycle import unlock_operator as unlock_operator  # noqa: E402, PLC0414

# Password changes and resets live in ``sessions_passwords``
# (split for size); re-exported here so callers see one module.
from frostline.sessions_passwords import _set_password as _set_password  # noqa: E402, PLC0414
from frostline.sessions_passwords import change_password as change_password  # noqa: E402, PLC0414
from frostline.sessions_passwords import reset_password as reset_password  # noqa: E402, PLC0414
