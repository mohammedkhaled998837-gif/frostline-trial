"""Document legal hold and disposition, split from ``documents_workflow``.

Place and release a legal hold, and final disposition once
retention has run out. Every operation re-reads the document
inside the write transaction and updates with a guard, so a
concurrent change surfaces as a typed error instead of a lost
update.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.db import transaction
from frostline.documents_common import (
    DISPOSITION_METHODS,
    _audit,
    _past_or_today,
    _policy_row,
    _row,
    disposition_due_date,
    present,
)
from frostline.documents_schema import require_documents_schema
from frostline.errors import ConflictError, StateError
from frostline.timeutil import now_ts
from frostline.validation import require_choice, require_text


def place_legal_hold(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Freeze disposition of a document until the hold is released."""
    require_documents_schema(conn)
    cleaned_reason = require_text(reason, field="legal hold reason", max_length=500)
    with transaction(conn):
        row = _row(conn, number)
        if row["disposed_date"]:
            raise StateError(f"document {row['number']} is already disposed")
        if row["legal_hold"]:
            raise ConflictError(f"document {row['number']} is already on legal hold")
        conn.execute(
            "UPDATE documents SET legal_hold = 1, legal_hold_reason = ?, "
            "legal_hold_at = ?, updated_at = ? WHERE id = ? AND legal_hold = 0",
            (cleaned_reason, now_ts(), now_ts(), row["id"]),
        )
        _audit(conn, actor, "documents.hold.place", str(row["number"]), {"reason": cleaned_reason})
        return present(conn, _row(conn, str(row["number"])))


def release_legal_hold(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Release a legal hold; disposition follows the normal dates."""
    require_documents_schema(conn)
    cleaned_reason = require_text(reason, field="release reason", max_length=500)
    with transaction(conn):
        row = _row(conn, number)
        if not row["legal_hold"]:
            raise StateError(f"document {row['number']} is not on legal hold")
        conn.execute(
            "UPDATE documents SET legal_hold = 0, legal_hold_reason = '', "
            "legal_hold_at = '', updated_at = ? WHERE id = ? AND legal_hold = 1",
            (now_ts(), row["id"]),
        )
        _audit(
            conn,
            actor,
            "documents.hold.release",
            str(row["number"]),
            {"reason": cleaned_reason},
        )
        return present(conn, _row(conn, str(row["number"])))


def dispose_document(
    conn: sqlite3.Connection,
    number: str,
    *,
    method: str,
    disposed_by: str,
    on_date: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Record final disposition once retention has run out.

    Refused while the document is not obsolete, is on legal hold,
    has no retention policy for its category, or its disposition
    due date has not been reached.
    """
    require_documents_schema(conn)
    cleaned_method = require_choice(method, DISPOSITION_METHODS, field="disposition method")
    cleaned_by = require_text(disposed_by, field="disposed by", max_length=120)
    disposed_day = _past_or_today(on_date, field="disposed date")
    with transaction(conn):
        row = _row(conn, number)
        if row["disposed_date"]:
            raise ConflictError(f"document {row['number']} is already disposed")
        if row["status"] != "obsolete":
            raise StateError(
                f"document {row['number']} is {row['status']}; "
                "only an obsolete document can be disposed"
            )
        if row["legal_hold"]:
            raise StateError(
                f"document {row['number']} is on legal hold: {row['legal_hold_reason']}"
            )
        due = disposition_due_date(conn, row)
        if not due:
            raise StateError(
                f"category {row['category']} has no retention policy; set one before disposing"
            )
        policy = _policy_row(conn, str(row["category"]))
        policy_action = str(policy["disposition_action"]) if policy is not None else ""
        if policy_action == "review":
            raise StateError(
                f"retention policy for {row['category']} says review; "
                "a human must re-judge the policy before any disposition"
            )
        if policy_action and cleaned_method != policy_action:
            raise StateError(
                f"retention policy for {row['category']} says {policy_action}; "
                f"disposing by {cleaned_method} would break it"
            )
        if disposed_day < date.fromisoformat(due):
            raise StateError(
                f"document {row['number']} is retained until {due}; disposition is not due yet"
            )
        cursor = conn.execute(
            "UPDATE documents SET disposed_date = ?, disposition_method = ?, "
            "disposed_by = ?, updated_at = ? WHERE id = ? AND disposed_date = '' "
            "AND legal_hold = 0",
            (disposed_day.isoformat(), cleaned_method, cleaned_by, now_ts(), row["id"]),
        )
        if cursor.rowcount != 1:
            raise StateError(f"document {row['number']} changed underneath this operation")
        _audit(
            conn,
            actor,
            "documents.dispose",
            str(row["number"]),
            {"method": cleaned_method, "disposed_date": disposed_day.isoformat()},
        )
        return present(conn, _row(conn, str(row["number"])))
