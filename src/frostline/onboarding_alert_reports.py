"""Onboarding expiry and review alert reports.

Split from :mod:`frostline.onboarding_reports`, which re-exports
these names and owns the compliance flag. These reports list paper
and periodic reviews that need attention within a window; they warn,
they never block."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.onboarding_common import on_date
from frostline.onboarding_schema import require_onboarding_schema
from frostline.timeutil import format_date
from frostline.validation import require_date, require_int_range

__all__ = [
    "document_expiry_alerts",
    "review_due_report",
]

_CASE_SELECT = (
    "SELECT c.*, cu.code AS customer_code, cu.name AS customer_name, "
    "cu.status AS customer_status, "
    "t.code AS template_code, t.review_interval_days "
    "FROM onboarding_cases c "
    "JOIN customers cu ON cu.id = c.customer_id "
    "JOIN onboarding_templates t ON t.id = c.template_id "
)


def _alert_window(
    conn: sqlite3.Connection, as_of: str | None, within_days: int
) -> tuple[date, int, str]:
    """Effective date, validated window, and horizon for alert reports."""
    require_onboarding_schema(conn)
    effective = on_date(as_of)
    window = require_int_range(within_days, field="within_days", minimum=0, maximum=3650)
    try:
        horizon = effective + timedelta(days=window)
    except OverflowError:
        horizon = date.max
    return effective, window, format_date(horizon)


def document_expiry_alerts(
    conn: sqlite3.Connection, *, as_of: str | None = None, within_days: int = 30
) -> dict[str, Any]:
    """Verified documents expired or expiring within the window.

    Only live cases count: paper on a rejected case is history, not
    an alert. Expired documents sort first, then soonest expiry.
    """
    effective, window, horizon = _alert_window(conn, as_of, within_days)
    rows = conn.execute(
        "SELECT d.item_code, d.label, d.kind, d.required, d.expires_at, "
        "d.reference, c.number AS case_number, c.status AS case_status, "
        "cu.code AS customer_code, cu.name AS customer_name "
        "FROM onboarding_documents d "
        "JOIN onboarding_cases c ON c.id = d.case_id "
        "JOIN customers cu ON cu.id = c.customer_id "
        "WHERE c.status <> 'rejected' AND d.status = 'verified' "
        "AND d.expires_at <> '' AND d.expires_at <= ? "
        "ORDER BY d.expires_at, cu.code, d.item_code",
        (horizon,),
    ).fetchall()
    alerts = []
    for row in rows:
        expiry = require_date(row["expires_at"], field="expires_at")
        alerts.append(
            {
                "customer_code": row["customer_code"],
                "customer_name": row["customer_name"],
                "case_number": row["case_number"],
                "case_status": row["case_status"],
                "item_code": row["item_code"],
                "label": row["label"],
                "kind": row["kind"],
                "required": bool(row["required"]),
                "reference": row["reference"],
                "expires_at": row["expires_at"],
                "days_left": (expiry - effective).days,
                "expired": expiry < effective,
            }
        )
    return {
        "as_of": format_date(effective),
        "within_days": window,
        "expired_count": sum(1 for alert in alerts if alert["expired"]),
        "expiring_count": sum(1 for alert in alerts if not alert["expired"]),
        "alerts": alerts,
    }


def review_due_report(
    conn: sqlite3.Connection, *, as_of: str | None = None, within_days: int = 30
) -> dict[str, Any]:
    """Approved/suspended cases whose periodic review is due soon.

    Overdue reviews sort first (most overdue at the top), then by
    review date. Suspended cases are included: their review still
    needs doing before reinstatement means anything.
    """
    effective, window, horizon = _alert_window(conn, as_of, within_days)
    rows = conn.execute(
        _CASE_SELECT + "WHERE c.status IN ('approved', 'suspended') "
        "AND c.next_review_at <> '' AND c.next_review_at <= ? "
        "ORDER BY c.next_review_at, cu.code",
        (horizon,),
    ).fetchall()
    due = []
    for row in rows:
        review = require_date(row["next_review_at"], field="next_review_at")
        due.append(
            {
                "customer_code": row["customer_code"],
                "customer_name": row["customer_name"],
                "case_number": row["number"],
                "case_status": row["status"],
                "risk_rating": row["risk_rating"],
                "next_review_at": row["next_review_at"],
                "last_reviewed_at": row["last_reviewed_at"],
                "days_until_review": (review - effective).days,
                "overdue": review < effective,
            }
        )
    return {
        "as_of": format_date(effective),
        "within_days": window,
        "overdue_count": sum(1 for entry in due if entry["overdue"]),
        "due_count": len(due),
        "cases": due,
    }
