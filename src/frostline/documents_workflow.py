"""Document workflow transitions, legal hold, and disposition.

The guarded transitions of the register: submit, return, approve,
obsolete, place and release a legal hold, and final disposition
once retention has run out. Every transition re-reads the document
inside the write transaction and updates with a status guard, so a
concurrent change surfaces as a typed :class:`StateError` instead
of a lost update.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import transaction
from frostline.documents_common import (
    _audit,
    _past_or_today,
    _row,
    add_months,
    present,
)
from frostline.documents_schema import require_documents_schema
from frostline.errors import StateError
from frostline.timeutil import now_ts, today_utc
from frostline.validation import optional_text, require_date, require_text

__all__ = [
    "approve_document",
    "dispose_document",
    "make_obsolete",
    "place_legal_hold",
    "release_legal_hold",
    "return_to_draft",
    "submit_for_review",
]


def _transition(
    conn: sqlite3.Connection,
    number: str,
    *,
    from_status: str,
    assignments: str,
    params: tuple[object, ...],
    verb: str,
) -> sqlite3.Row:
    row = _row(conn, number)
    if row["status"] != from_status:
        raise StateError(
            f"document {row['number']} is {row['status']}; only a {from_status} "
            f"document can be {verb}"
        )
    cursor = conn.execute(
        f"UPDATE documents SET {assignments}, updated_at = ? "  # noqa: S608
        "WHERE id = ? AND status = ?",
        (*params, now_ts(), row["id"], from_status),
    )
    if cursor.rowcount != 1:
        raise StateError(f"document {row['number']} changed underneath this operation")
    return _row(conn, str(row["number"]))


def submit_for_review(
    conn: sqlite3.Connection, number: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Move a draft into review."""
    require_documents_schema(conn)
    with transaction(conn):
        row = _transition(
            conn,
            number,
            from_status="draft",
            assignments="status = 'in_review'",
            params=(),
            verb="submitted for review",
        )
        _audit(conn, actor, "documents.submit", str(row["number"]), {})
        return present(conn, row)


def return_to_draft(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Send an in-review document back to draft."""
    require_documents_schema(conn)
    cleaned_reason = optional_text(reason, field="reason")
    with transaction(conn):
        row = _transition(
            conn,
            number,
            from_status="in_review",
            assignments="status = 'draft'",
            params=(),
            verb="returned to draft",
        )
        _audit(conn, actor, "documents.return", str(row["number"]), {"reason": cleaned_reason})
        return present(conn, row)


def approve_document(
    conn: sqlite3.Connection,
    number: str,
    *,
    approved_by: str,
    effective_date: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Approve an in-review document and set its review date."""
    require_documents_schema(conn)
    approver = require_text(approved_by, field="approved by", max_length=120)
    effective = (
        today_utc()
        if effective_date is None
        else require_date(effective_date, field="effective date")
    )
    with transaction(conn):
        row = _row(conn, number)
        review_due = add_months(effective, int(row["review_interval_months"]))
        row = _transition(
            conn,
            number,
            from_status="in_review",
            assignments=(
                "status = 'approved', effective_date = ?, review_due_date = ?, "
                "approved_at = ?, approved_by = ?"
            ),
            params=(effective.isoformat(), review_due.isoformat(), now_ts(), approver),
            verb="approved",
        )
        _audit(
            conn,
            actor,
            "documents.approve",
            str(row["number"]),
            {
                "version_no": int(row["current_version"]),
                "effective_date": effective.isoformat(),
                "review_due_date": review_due.isoformat(),
            },
        )
        return present(conn, row)


def make_obsolete(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str,
    on_date: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Retire a document; the retention clock starts here."""
    require_documents_schema(conn)
    cleaned_reason = require_text(reason, field="reason", max_length=500)
    obsolete_day = _past_or_today(on_date, field="obsolete date")
    with transaction(conn):
        row = _row(conn, number)
        if row["status"] == "obsolete":
            raise StateError(f"document {row['number']} is already obsolete")
        cursor = conn.execute(
            "UPDATE documents SET status = 'obsolete', obsolete_date = ?, "
            "obsolete_reason = ?, updated_at = ? WHERE id = ? AND status <> 'obsolete'",
            (obsolete_day.isoformat(), cleaned_reason, now_ts(), row["id"]),
        )
        if cursor.rowcount != 1:
            raise StateError(f"document {row['number']} changed underneath this operation")
        row = _row(conn, str(row["number"]))
        _audit(
            conn,
            actor,
            "documents.obsolete",
            str(row["number"]),
            {"reason": cleaned_reason, "obsolete_date": obsolete_day.isoformat()},
        )
        return present(conn, row)


# Legal hold and disposition live in ``documents_disposition``
# (split for size); re-exported here so callers see one workflow.
from frostline.documents_disposition import (  # noqa: E402
    dispose_document,
    place_legal_hold,
    release_legal_hold,
)
