"""Session and login listings for operator sessions.

Split seam from :mod:`frostline.sessions_verify` (the session
judgement crossed the size cap); that module re-exports
everything here. Listings are newest first, optionally for one
operator or one status/outcome, and session rows are presented
exactly as elsewhere so no listing path can leak a digest.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.sessions_common import (
    SESSION_SELECT,
    SESSION_STATUSES,
    clean_username,
    present_session,
)
from frostline.sessions_schema import require_sessions_schema
from frostline.timeutil import now_ts
from frostline.validation import add_filter, choice_clause, paged_select, require_pagination


def _username_filter(column: str, username: str | None) -> tuple[list[str], list[object]]:
    """Seed a list query's clauses/params with the username filter."""
    clauses: list[str] = []
    params: list[object] = []
    add_filter(
        clauses,
        params,
        f"{column} = ?",
        clean_username(username) if username is not None else None,
    )
    return clauses, params


def list_sessions(
    conn: sqlite3.Connection,
    *,
    username: str | None = None,
    status: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Sessions newest first, optionally for one operator or status."""
    require_sessions_schema(conn)
    require_pagination(limit, offset)
    clauses, params = _username_filter("o.username", username)
    choice_clause(clauses, params, "s.status", status, SESSION_STATUSES, field="status")
    rows = paged_select(
        conn, SESSION_SELECT, clauses, params, order_by="s.id DESC", limit=limit, offset=offset
    )
    at = now_ts()
    return [present_session(row, at=at) for row in rows]


def login_history(
    conn: sqlite3.Connection,
    *,
    username: str | None = None,
    outcome: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Login audit newest first, optionally for one name or outcome."""
    require_sessions_schema(conn)
    require_pagination(limit, offset)
    clauses, params = _username_filter("username", username)
    choice_clause(clauses, params, "outcome", outcome, ("success", "denied"), field="outcome")
    rows = paged_select(
        conn,
        "SELECT id, operator_id, username, outcome, reason, attempted_at FROM login_attempts",
        clauses,
        params,
        order_by="id DESC",
        limit=limit,
        offset=offset,
    )
    return [
        {
            "id": int(row["id"]),
            "operator_id": int(row["operator_id"]) if row["operator_id"] is not None else None,
            "username": str(row["username"]),
            "outcome": str(row["outcome"]),
            "reason": str(row["reason"]),
            "attempted_at": str(row["attempted_at"]),
        }
        for row in rows
    ]
