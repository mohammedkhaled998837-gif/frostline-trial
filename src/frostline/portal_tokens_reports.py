"""Read-side reports over portal tokens: log, usage, expiry.

Split from :mod:`frostline.portal_tokens` at the reporting seam;
the service module re-exports these so callers have one import.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline.db import fetch_all
from frostline.errors import ValidationError
from frostline.portal_tokens_common import OUTCOMES, ROW_SELECT, present_token
from frostline.portal_tokens_schema import require_portal_tokens_schema
from frostline.timeutil import format_ts, normalize_ts, now_ts, parse_ts, today_utc
from frostline.validation import (
    add_filter,
    code_clause,
    presented_choice_page,
    require_int_range,
    require_pagination,
    where_clause,
)


def access_log(
    conn: sqlite3.Connection,
    *,
    token_id: int | None = None,
    customer_code: str | None = None,
    outcome: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Access attempts newest first, optionally filtered."""
    require_portal_tokens_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if token_id is not None and (
        isinstance(token_id, bool) or not isinstance(token_id, int) or token_id <= 0
    ):
        raise ValidationError(f"token id must be a positive whole number, got {token_id!r}")
    add_filter(clauses, params, "l.token_id = ?", token_id)
    code_clause(clauses, params, "c.code", customer_code, field="customer_code")
    return presented_choice_page(
        conn,
        "SELECT l.id, l.token_id, c.code AS customer_code, t.token_prefix, "
        "l.scope, l.resource, l.outcome, l.reason, l.accessed_at "
        "FROM portal_access_log l "
        "LEFT JOIN portal_tokens t ON t.id = l.token_id "
        "LEFT JOIN customers c ON c.id = l.customer_id",
        (("l.outcome", outcome, OUTCOMES, "outcome"),),
        clauses=clauses,
        params=params,
        order_by="l.id DESC",
        limit=limit,
        offset=offset,
        present=_present_access,
    )


def _present_access(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "token_id": int(row["token_id"]) if row["token_id"] is not None else None,
        "customer_code": str(row["customer_code"]) if row["customer_code"] else "",
        "token_prefix": str(row["token_prefix"]) if row["token_prefix"] else "",
        "scope": str(row["scope"]),
        "resource": str(row["resource"]),
        "outcome": str(row["outcome"]),
        "reason": str(row["reason"]),
        "accessed_at": str(row["accessed_at"]),
    }


def usage_report(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    on_date: str | None = None,
) -> dict[str, Any]:
    """Granted-request counts against daily limits for one UTC day."""
    require_portal_tokens_schema(conn)
    if on_date is None:
        day = today_utc().isoformat()
    elif isinstance(on_date, str) and on_date.strip():
        day = normalize_ts(on_date, field="on_date")[:10]
    else:
        raise ValidationError(f"on_date must be a date like 2026-12-26, got {on_date!r}")
    clauses: list[str] = []
    params: list[object] = [day]
    code_clause(clauses, params, "c.code", customer_code, field="customer_code")
    rows = fetch_all(
        conn,
        "SELECT t.id, c.code AS customer_code, t.label, t.token_prefix, "  # noqa: S608
        "t.status, t.daily_limit, COALESCE(u.request_count, 0) AS used "
        "FROM portal_tokens t JOIN customers c ON c.id = t.customer_id "
        "LEFT JOIN portal_token_usage u "
        "ON u.token_id = t.id AND u.usage_date = ? "
        f"{where_clause(clauses)} ORDER BY c.code, t.id",
        tuple(params),
    )
    tokens: list[dict[str, Any]] = [
        {
            "token_id": int(row["id"]),
            "customer_code": str(row["customer_code"]),
            "label": str(row["label"]),
            "token_prefix": str(row["token_prefix"]),
            "status": str(row["status"]),
            "used": int(row["used"]),
            "daily_limit": int(row["daily_limit"]),
            "remaining": max(int(row["daily_limit"]) - int(row["used"]), 0),
        }
        for row in rows
    ]
    return {
        "date": day,
        "tokens": tokens,
        "total_used": sum(entry["used"] for entry in tokens),
        "at_limit_count": sum(1 for entry in tokens if entry["used"] >= entry["daily_limit"]),
    }


def expiring_tokens(conn: sqlite3.Connection, *, within_days: int = 30) -> dict[str, Any]:
    """Active tokens expiring within the window (already-expired first)."""
    require_portal_tokens_schema(conn)
    days = require_int_range(within_days, field="within_days", minimum=0, maximum=3650)
    now = now_ts()
    horizon = format_ts(parse_ts(now) + timedelta(days=days))
    rows = fetch_all(
        conn,
        f"{ROW_SELECT} WHERE t.status = 'active' AND t.expires_at <> '' "
        "AND t.expires_at <= ? ORDER BY t.expires_at, t.id",
        (horizon,),
    )
    tokens = [present_token(row, at=now) for row in rows]
    return {
        "within_days": days,
        "tokens": tokens,
        "expired_count": sum(1 for entry in tokens if entry["expired"]),
        "expiring_count": sum(1 for entry in tokens if not entry["expired"]),
    }
