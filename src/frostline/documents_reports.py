"""Document register reports: review, disposition, acknowledgements.

Three chase lists and a summary. Review-due covers approved
documents whose next review is overdue or falls inside a window.
Disposition-due covers obsolete documents not yet disposed, judged
against the derived due date: rows blocked by a legal hold and
rows whose category has no retention policy are listed with their
reason, never silently dropped, because both need a human decision
rather than a shredder. The acknowledgement report shows, per
approved document, who still has to confirm the current version.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.db import fetch_all
from frostline.documents_common import (
    SELECT_DOCUMENT,
    _row,
    disposition_due_date,
    present,
)
from frostline.documents_schema import require_documents_schema
from frostline.errors import ValidationError
from frostline.timeutil import today_utc
from frostline.validation import require_date, require_int_range, where_clause


def _as_of(value: str | None) -> date:
    return today_utc() if value is None else require_date(value, field="as of")


def _window(as_of: str | None, within_days: int) -> tuple[date, int, date]:
    """Judge day, validated window, and clamped horizon for a report."""
    day = _as_of(as_of)
    window = require_int_range(within_days, field="within days", minimum=0, maximum=3650)
    try:
        horizon = day + timedelta(days=window)
    except OverflowError:
        horizon = date.max
    return day, window, horizon


def review_due_report(
    conn: sqlite3.Connection,
    *,
    as_of: str | None = None,
    within_days: int = 30,
) -> dict[str, Any]:
    """Approved documents overdue for review or due within a window."""
    require_documents_schema(conn)
    day, window, horizon = _window(as_of, within_days)
    rows = fetch_all(
        conn,
        f"{SELECT_DOCUMENT} WHERE d.status = 'approved' "
        "AND d.review_due_date <> '' AND d.review_due_date <= ? "
        "ORDER BY d.review_due_date, d.number",
        (horizon.isoformat(),),
    )
    entries = []
    for row in rows:
        due = date.fromisoformat(str(row["review_due_date"]))
        entry = present(conn, row)
        entry["days_until_due"] = (due - day).days
        entry["overdue"] = due < day
        entries.append(entry)
    return {
        "as_of": day.isoformat(),
        "within_days": window,
        "overdue_count": sum(1 for entry in entries if entry["overdue"]),
        "documents": entries,
    }


def disposition_due_report(
    conn: sqlite3.Connection,
    *,
    as_of: str | None = None,
    within_days: int = 0,
) -> dict[str, Any]:
    """Obsolete documents awaiting disposition, with blockers named.

    A row is ``due`` when its derived disposition date has been
    reached (or falls inside ``within_days``), it is not on legal
    hold, and it has not been disposed. Held and policy-less rows
    are reported separately so they are chased, not forgotten.
    """
    require_documents_schema(conn)
    day, window, horizon = _window(as_of, within_days)
    rows = fetch_all(
        conn,
        f"{SELECT_DOCUMENT} WHERE d.status = 'obsolete' "
        "AND d.disposed_date = '' ORDER BY d.obsolete_date, d.number",
    )
    due: list[dict[str, Any]] = []
    on_hold: list[dict[str, Any]] = []
    no_policy: list[dict[str, Any]] = []
    not_yet_due = 0
    for row in rows:
        entry = present(conn, row)
        due_date = disposition_due_date(conn, row)
        entry["disposition_due_date"] = due_date
        if row["legal_hold"]:
            entry["blocked_reason"] = "legal_hold"
            on_hold.append(entry)
        elif not due_date:
            entry["blocked_reason"] = "no_retention_policy"
            no_policy.append(entry)
        elif date.fromisoformat(due_date) <= horizon:
            entry["days_overdue"] = (day - date.fromisoformat(due_date)).days
            due.append(entry)
        else:
            not_yet_due += 1
    due.sort(key=lambda entry: str(entry["disposition_due_date"]))
    return {
        "as_of": day.isoformat(),
        "within_days": window,
        "due_count": len(due),
        "on_hold_count": len(on_hold),
        "no_policy_count": len(no_policy),
        "not_yet_due_count": not_yet_due,
        "due": due,
        "on_hold": on_hold,
        "no_policy": no_policy,
    }


def acknowledgement_report(
    conn: sqlite3.Connection,
    *,
    number: str | None = None,
    outstanding_only: bool = False,
) -> dict[str, Any]:
    """Acknowledgement compliance for current approved versions."""
    require_documents_schema(conn)
    if not isinstance(outstanding_only, bool):
        raise ValidationError(f"outstanding_only must be true or false, got {outstanding_only!r}")
    clauses = ["d.status = 'approved'"]
    params: list[object] = []
    if number is not None:
        row = _row(conn, number)
        clauses.append("d.id = ?")
        params.append(row["id"])
    select = (
        "SELECT d.number, d.title, d.current_version, w.code AS worker_code, "
        "w.name AS worker_name, a.required_at, a.acknowledged_at "
        "FROM documents d "
        "JOIN document_acknowledgements a ON a.document_id = d.id "
        "AND a.version_no = d.current_version "
        "JOIN labour_workers w ON w.id = a.worker_id"
    )
    rows = fetch_all(
        conn,
        f"{select} {where_clause(clauses)} ORDER BY d.number, w.code",
        tuple(params),
    )
    documents: dict[str, dict[str, Any]] = {}
    for row in rows:
        entry = documents.setdefault(
            str(row["number"]),
            {
                "number": row["number"],
                "title": row["title"],
                "version_no": int(row["current_version"]),
                "required": 0,
                "acknowledged": 0,
                "outstanding_workers": [],
            },
        )
        entry["required"] += 1
        if row["acknowledged_at"]:
            entry["acknowledged"] += 1
        else:
            entry["outstanding_workers"].append(
                {
                    "worker_code": row["worker_code"],
                    "worker_name": row["worker_name"],
                    "required_at": row["required_at"],
                }
            )
    entries = []
    for entry in documents.values():
        required = int(entry["required"])
        acknowledged = int(entry["acknowledged"])
        entry["compliance_bp"] = acknowledged * 10000 // required if required else None
        if outstanding_only and acknowledged == required:
            continue
        entries.append(entry)
    total_required = sum(int(entry["required"]) for entry in documents.values())
    total_acknowledged = sum(int(entry["acknowledged"]) for entry in documents.values())
    return {
        "documents": entries,
        "total_required": total_required,
        "total_acknowledged": total_acknowledged,
        "compliance_bp": (total_acknowledged * 10000 // total_required if total_required else None),
    }


def register_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    """Register counts by status and category, plus hold/disposed."""
    require_documents_schema(conn)
    by_status = {
        str(row["status"]): int(row["n"])
        for row in fetch_all(conn, "SELECT status, COUNT(*) AS n FROM documents GROUP BY status")
    }
    by_category = [
        {
            "category": row["category"],
            "documents": int(row["n"]),
            "approved": int(row["approved"]),
            "obsolete": int(row["obsolete"]),
        }
        for row in fetch_all(
            conn,
            "SELECT category, COUNT(*) AS n, "
            "SUM(status = 'approved') AS approved, "
            "SUM(status = 'obsolete') AS obsolete "
            "FROM documents GROUP BY category ORDER BY category",
        )
    ]
    totals = fetch_all(
        conn,
        "SELECT COUNT(*) AS documents, SUM(legal_hold) AS on_hold, "
        "SUM(disposed_date <> '') AS disposed FROM documents",
    )[0]
    return {
        "documents": int(totals["documents"] or 0),
        "by_status": by_status,
        "by_category": by_category,
        "on_legal_hold": int(totals["on_hold"] or 0),
        "disposed": int(totals["disposed"] or 0),
    }
