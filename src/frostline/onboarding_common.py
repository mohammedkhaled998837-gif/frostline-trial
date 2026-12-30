"""Shared helpers for the onboarding service modules.

Split from :mod:`frostline.onboarding` at the helper seam: row
lookups, presentation, and the approval gates that templates,
documents, workflow, and reports all consult. Keeping the gates
here means approval, reinstatement, review, and the compliance flag
can never drift into disagreeing about what "paper in order" means.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any, cast

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.timeutil import now_ts, today_utc
from frostline.validation import (
    require_choice,
    require_code,
    require_date,
    require_text,
)

TEMPLATE_STATUSES = ("active", "retired")
DOCUMENT_KINDS = ("licence", "insurance", "food_safety", "tax_id", "other")
CASE_STATUSES = ("draft", "in_review", "approved", "rejected", "suspended")
DOCUMENT_STATUSES = ("pending", "received", "verified", "rejected", "waived")
RISK_RATINGS = ("low", "medium", "high")


def on_date(value: str | None) -> date:
    """The effective date for a decision; today UTC unless given."""
    if value is None:
        return today_utc()
    return require_date(value, field="on date")


def require_flag(value: object, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false, got {value!r}")
    return value


def clean_item(raw: object) -> dict[str, Any]:
    """Validate one checklist item mapping (template or ad-hoc)."""
    if not isinstance(raw, dict):
        raise ValidationError(f"template item must be a mapping, got {raw!r}")
    return {
        "item_code": require_code(raw.get("item_code", ""), field="item code"),
        "label": require_text(raw.get("label", ""), field="item label"),
        "kind": require_choice(raw.get("kind", ""), DOCUMENT_KINDS, field="document kind"),
        "required": require_flag(raw.get("required", True), field="required"),
        "requires_expiry": require_flag(raw.get("requires_expiry", False), field="requires_expiry"),
    }


def template_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    cleaned = require_code(code, field="template code")
    row = conn.execute("SELECT * FROM onboarding_templates WHERE code = ?", (cleaned,)).fetchone()
    if row is None:
        raise NotFoundError("onboarding template", cleaned)
    return cast(sqlite3.Row, row)


def case_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    cleaned = require_code(number, field="case number")
    row = conn.execute(
        "SELECT c.*, cu.code AS customer_code, cu.name AS customer_name, "
        "t.code AS template_code, t.review_interval_days "
        "FROM onboarding_cases c "
        "JOIN customers cu ON cu.id = c.customer_id "
        "JOIN onboarding_templates t ON t.id = c.template_id "
        "WHERE c.number = ?",
        (cleaned,),
    ).fetchone()
    if row is None:
        raise NotFoundError("onboarding case", cleaned)
    return cast(sqlite3.Row, row)


def live_case(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    """Case row for a mutation; rejected cases are frozen history."""
    row = case_row(conn, number)
    if row["status"] == "rejected":
        raise StateError(f"case {row['number']} is rejected and cannot be changed")
    return row


def touch_case(conn: sqlite3.Connection, case_id: int) -> None:
    conn.execute("UPDATE onboarding_cases SET updated_at = ? WHERE id = ?", (now_ts(), case_id))


def insert_document_row(conn: sqlite3.Connection, case_id: int, item: Any, stamp: str) -> None:
    """Snapshot one checklist item into a case document row."""
    conn.execute(
        "INSERT INTO onboarding_documents "
        "(case_id, item_code, label, kind, required, requires_expiry, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            case_id,
            item["item_code"],
            item["label"],
            item["kind"],
            int(item["required"]),
            int(item["requires_expiry"]),
            stamp,
            stamp,
        ),
    )


def document_rows(conn: sqlite3.Connection, case_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM onboarding_documents WHERE case_id = ? ORDER BY item_code",
            (case_id,),
        )
    )


def document_row(conn: sqlite3.Connection, case_id: int, item_code: str) -> sqlite3.Row:
    cleaned = require_code(item_code, field="item code")
    row = conn.execute(
        "SELECT * FROM onboarding_documents WHERE case_id = ? AND item_code = ?",
        (case_id, cleaned),
    ).fetchone()
    if row is None:
        raise NotFoundError("onboarding document", cleaned)
    return cast(sqlite3.Row, row)


def present_document(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "item_code": row["item_code"],
        "label": row["label"],
        "kind": row["kind"],
        "required": bool(row["required"]),
        "requires_expiry": bool(row["requires_expiry"]),
        "status": row["status"],
        "reference": row["reference"],
        "issued_at": row["issued_at"],
        "expires_at": row["expires_at"],
        "verified_at": row["verified_at"],
        "verified_by": row["verified_by"],
        "rejection_reason": row["rejection_reason"],
        "waiver_reason": row["waiver_reason"],
        "note": row["note"],
    }


def present_case(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    documents = [present_document(doc) for doc in document_rows(conn, int(row["id"]))]
    required = [doc for doc in documents if doc["required"]]
    return {
        "number": row["number"],
        "customer_code": row["customer_code"],
        "customer_name": row["customer_name"],
        "template_code": row["template_code"],
        "status": row["status"],
        "risk_rating": row["risk_rating"],
        "submitted_at": row["submitted_at"],
        "decided_at": row["decided_at"],
        "decision_reason": row["decision_reason"],
        "approved_at": row["approved_at"],
        "next_review_at": row["next_review_at"],
        "last_reviewed_at": row["last_reviewed_at"],
        "suspended_at": row["suspended_at"],
        "suspension_reason": row["suspension_reason"],
        "note": row["note"],
        "required_total": len(required),
        "required_satisfied": sum(1 for doc in required if doc["status"] in APPROVE_OK),
        "documents": documents,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


# Approval gates live in onboarding_approval_gates; re-exported so
# existing onboarding_common imports keep working.
from frostline.onboarding_approval_gates import APPROVE_OK as APPROVE_OK  # noqa: E402, PLC0414
from frostline.onboarding_approval_gates import SUBMIT_OK as SUBMIT_OK  # noqa: E402, PLC0414
from frostline.onboarding_approval_gates import expired_required as expired_required  # noqa: E402, PLC0414
from frostline.onboarding_approval_gates import next_review_date as next_review_date  # noqa: E402, PLC0414
from frostline.onboarding_approval_gates import (  # noqa: E402
    require_approvable as require_approvable,  # noqa: PLC0414
)
