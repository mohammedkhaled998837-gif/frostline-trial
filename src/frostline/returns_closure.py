"""Return closure: credit-note linkage, closing, and cancellation.

Split from :mod:`frostline.returns_inspection` (which owns per-line
dispositions) so each module stays reviewable. Closing requires
every received unit to be dispositioned; the billing credit note
number is recorded once issued -- issuing credit itself remains
billing's job.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import ConflictError, NotFoundError, StateError
from frostline.returns import (
    _require_status,
    _return_dict,
    _return_row,
    _suggested_credit,
    audit_return,
)
from frostline.returns_schema import require_returns_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_code


def _validate_credit_note(conn: sqlite3.Connection, rma: sqlite3.Row, number: str) -> str:
    normalized = require_code(number, field="credit note number")
    row = conn.execute(
        "SELECT customer_id, status FROM credit_notes WHERE number = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("credit note", normalized)
    if int(row["customer_id"]) != int(rma["customer_id"]):
        raise ConflictError(
            f"credit note {normalized} belongs to another customer, not {rma['customer_code']}"
        )
    if str(row["status"]) == "void":
        raise StateError(f"credit note {normalized} is void; a voided note cannot settle a return")
    spent = conn.execute(
        "SELECT number FROM return_authorizations WHERE credit_note_number = ? AND id != ?",
        (normalized, rma["id"]),
    ).fetchone()
    if spent is not None:
        raise ConflictError(
            f"credit note {normalized} already settles return "
            f"{spent['number']}; one note cannot settle two returns"
        )
    return normalized


def record_credit_note(
    conn: sqlite3.Connection,
    number: str,
    *,
    credit_note_number: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Record the billing credit note issued for this return."""
    require_returns_schema(conn)
    with db_module.transaction(conn):
        rma = _return_row(conn, number)
        _require_status(rma, ("inspected", "closed"), "record a credit note for")
        if rma["credit_note_number"]:
            raise ConflictError(
                f"return {rma['number']} already records credit note {rma['credit_note_number']}"
            )
        normalized = _validate_credit_note(conn, rma, credit_note_number)
        conn.execute(
            "UPDATE return_authorizations SET credit_note_number = ?, updated_at = ? WHERE id = ?",
            (normalized, now_ts(), rma["id"]),
        )
        audit_return(conn, actor, "credit_note", rma["number"], {"credit_note_number": normalized})
        return _return_dict(conn, _return_row(conn, str(rma["number"])))


def close_return(
    conn: sqlite3.Connection,
    number: str,
    *,
    credit_note_number: str | None = None,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Close a return once every received unit is dispositioned.

    Closing with units still outstanding writes the shortfall off as
    never-arrived; the outstanding quantity stays on the record.
    """
    require_returns_schema(conn)
    with db_module.transaction(conn):
        rma = _return_row(conn, number)
        _require_status(rma, ("received", "inspected"), "close")
        totals = conn.execute(
            "SELECT COALESCE(SUM(received_qty), 0) AS received, "
            "COALESCE(SUM(restocked_qty + quarantined_qty + disposed_qty), 0) "
            "AS dispositioned FROM return_lines WHERE return_id = ?",
            (rma["id"],),
        ).fetchone()
        awaiting = int(totals["received"]) - int(totals["dispositioned"])
        if awaiting > 0:
            raise StateError(
                f"return {rma['number']} still has {awaiting} received units "
                "awaiting inspection; disposition them before closing"
            )
        normalized = ""
        if credit_note_number:
            if rma["credit_note_number"]:
                raise ConflictError(
                    f"return {rma['number']} already records credit note "
                    f"{rma['credit_note_number']}"
                )
            normalized = _validate_credit_note(conn, rma, credit_note_number)
        credit = _suggested_credit(conn, rma)
        conn.execute(
            "UPDATE return_authorizations SET status = 'closed', closed_at = ?, "
            "suggested_credit_cents = ?, credit_note_number = ?, "
            "note = CASE WHEN ? != '' THEN ? ELSE note END, updated_at = ? "
            "WHERE id = ?",
            (
                now_ts(),
                credit["suggested_credit_cents"],
                normalized or str(rma["credit_note_number"]),
                optional_text(note, field="note", max_length=500),
                optional_text(note, field="note", max_length=500),
                now_ts(),
                rma["id"],
            ),
        )
        audit_return(
            conn,
            actor,
            "close",
            rma["number"],
            {
                "suggested_credit_cents": credit["suggested_credit_cents"],
                "credit_note_number": normalized or str(rma["credit_note_number"]),
            },
        )
        return _return_dict(conn, _return_row(conn, str(rma["number"])))


def cancel_return(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Cancel an authorization nothing has been received against."""
    require_returns_schema(conn)
    with db_module.transaction(conn):
        rma = _return_row(conn, number)
        _require_status(rma, ("authorized",), "cancel")
        received = conn.execute(
            "SELECT COALESCE(SUM(received_qty), 0) AS received FROM return_lines "
            "WHERE return_id = ?",
            (rma["id"],),
        ).fetchone()
        if int(received["received"]) > 0:
            raise StateError(
                f"return {rma['number']} has received units; inspect and "
                "close it instead of cancelling"
            )
        clean_reason = optional_text(reason, field="reason", max_length=500)
        conn.execute(
            "UPDATE return_authorizations SET status = 'cancelled', "
            "cancelled_at = ?, note = CASE WHEN ? != '' THEN ? ELSE note END, "
            "updated_at = ? WHERE id = ?",
            (now_ts(), clean_reason, clean_reason, now_ts(), rma["id"]),
        )
        audit_return(conn, actor, "cancel", rma["number"], {"reason": clean_reason})
        return _return_dict(conn, _return_row(conn, str(rma["number"])))
