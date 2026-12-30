"""Shared helpers for the document register modules.

Row lookup, presentation, the derived disposition date, and the
small validation helpers every document service needs live here
once; ``documents`` (register and workflow),
``documents_acknowledgements``, and ``documents_reports`` build on
them.
"""

from __future__ import annotations

import calendar
import sqlite3
from datetime import date
from typing import Any

from frostline import audit
from frostline.db import fetch_one
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.timeutil import today_utc
from frostline.validation import require_code, require_date, require_text

DOCUMENT_STATUSES = ("draft", "in_review", "approved", "obsolete")
DISPOSITION_ACTIONS = ("destroy", "archive", "review")
DISPOSITION_METHODS = ("destroy", "archive")

SELECT_DOCUMENT = (
    "SELECT d.*, s.code AS site_code FROM documents d LEFT JOIN sites s ON s.id = d.site_id"
)


def add_months(day: date, months: int) -> date:
    """``day`` shifted by whole months, clamped to the month end."""
    total = day.year * 12 + (day.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    if not 1 <= year <= 9999:
        raise ValidationError(f"{day} shifted by {months} months runs past the calendar")
    clamped = min(day.day, calendar.monthrange(year, month)[1])
    return date(year, month, clamped)


def add_years(day: date, years: int) -> date:
    """``day`` shifted by whole years (29 Feb lands on 28 Feb)."""
    return add_months(day, years * 12)


def _audit(
    conn: sqlite3.Connection, actor: str | None, action: str, number: str, detail: dict[str, Any]
) -> None:
    audit.record(conn, actor, action, "document", number, detail)


def _row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    cleaned = require_text(number, field="document number", max_length=32).upper()
    row = fetch_one(conn, f"{SELECT_DOCUMENT} WHERE d.number = ?", (cleaned,))
    if row is None:
        raise NotFoundError("document", cleaned)
    return row


def _policy_row(conn: sqlite3.Connection, category: str) -> sqlite3.Row | None:
    return fetch_one(
        conn,
        "SELECT * FROM document_retention_policies WHERE category = ?",
        (category,),
    )


def disposition_due_date(conn: sqlite3.Connection, row: sqlite3.Row) -> str:
    """Derived disposition date for an obsolete document, or ''.

    Empty when the document is not obsolete or its category has no
    retention policy -- both mean "not disposable", for different
    reasons the disposition report keeps apart.
    """
    if row["status"] != "obsolete" or not row["obsolete_date"]:
        return ""
    policy = _policy_row(conn, str(row["category"]))
    if policy is None:
        return ""
    obsolete = date.fromisoformat(str(row["obsolete_date"]))
    try:
        return add_years(obsolete, int(policy["retention_years"])).isoformat()
    except ValidationError:
        return date.max.isoformat()


def present(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """One document as an operator-facing dict."""
    return {
        "number": row["number"],
        "title": row["title"],
        "category": row["category"],
        "owner": row["owner"],
        "site_code": row["site_code"],
        "status": row["status"],
        "current_version": int(row["current_version"]),
        "review_interval_months": int(row["review_interval_months"]),
        "effective_date": row["effective_date"],
        "review_due_date": row["review_due_date"],
        "approved_at": row["approved_at"],
        "approved_by": row["approved_by"],
        "obsolete_date": row["obsolete_date"],
        "obsolete_reason": row["obsolete_reason"],
        "legal_hold": bool(row["legal_hold"]),
        "legal_hold_reason": row["legal_hold_reason"],
        "legal_hold_at": row["legal_hold_at"],
        "disposition_due_date": disposition_due_date(conn, row),
        "disposed_date": row["disposed_date"],
        "disposition_method": row["disposition_method"],
        "disposed_by": row["disposed_by"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _site_id(conn: sqlite3.Connection, site_code: str | None) -> int | None:
    if site_code is None:
        return None
    code = require_code(site_code, field="site code")
    row = fetch_one(conn, "SELECT id, status FROM sites WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError("site", code)
    if row["status"] == "closed":
        raise StateError(f"site {code} is closed")
    return int(row["id"])


def _past_or_today(value: str | None, *, field: str) -> date:
    day = today_utc() if value is None else require_date(value, field=field)
    if day > today_utc():
        raise ValidationError(f"{field} {day} is in the future")
    return day
