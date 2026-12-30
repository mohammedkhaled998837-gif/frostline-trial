"""Settling credit without an invoice: refund it or void it.

Refunding settles the warehouse's debt to the customer in cash
without touching any invoice. Voiding is only for notes that were
never touched; once credit has moved, the note is part of the money
trail. Applying credit to an invoice lives in
:mod:`frostline.billing_extras_apply`, which re-exports these names.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, billing_extras, db
from frostline.billing_void_dates import void_moment
from frostline.errors import StateError, ValidationError
from frostline.money import format_money
from frostline.timeutil import now_ts, require_not_future
from frostline.validation import actor_name, optional_text, require_choice, require_positive_int


def _refresh_note_status(conn: sqlite3.Connection, note: sqlite3.Row) -> str:
    """Recompute a credit note's status from its fresh balances."""
    fresh = billing_extras.note_row(conn, str(note["number"]))
    status = billing_extras.status_for(
        int(fresh["amount_cents"]),
        int(fresh["applied_cents"]),
        int(fresh["refunded_cents"]),
    )
    conn.execute("UPDATE credit_notes SET status = ? WHERE id = ?", (status, int(note["id"])))
    return status


def refund_credit(
    conn: sqlite3.Connection,
    number: str,
    *,
    amount_cents: int | None = None,
    method: str = "bank",
    reference: str = "",
    refunded_at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Refund unapplied credit in cash instead of applying it.

    Partial refunds are allowed; the remainder stays available to
    apply. A refund never touches an invoice: it settles the
    warehouse's debt to the customer directly.
    """
    note = billing_extras.note_row(conn, number)
    if note["status"] == "void":
        raise StateError(f"credit note {note['number']} is void and cannot be refunded")
    remaining = billing_extras.remaining_cents(note)
    if remaining <= 0:
        raise StateError(f"credit note {note['number']} has no credit remaining")
    amount = (
        remaining
        if amount_cents is None
        else require_positive_int(amount_cents, field="refund amount")
    )
    if amount > remaining:
        raise ValidationError(
            f"refunding {format_money(amount)} exceeds the "
            f"{format_money(remaining)} remaining on credit note {note['number']}"
        )
    refund_method = require_choice(method, billing_extras.REFUND_METHODS, field="refund method")
    refund_reference = optional_text(reference, field="refund reference", max_length=120)
    refunded_ts = require_not_future(refunded_at, field="refunded at") if refunded_at else now_ts()
    with db.transaction(conn):
        claim = conn.execute(
            "UPDATE credit_notes SET refunded_cents = refunded_cents + ? "
            "WHERE id = ? AND status != 'void' "
            "AND applied_cents + refunded_cents + ? <= amount_cents",
            (amount, int(note["id"]), amount),
        )
        if claim.rowcount != 1:
            raise StateError(
                f"credit note {note['number']} no longer has "
                f"{format_money(amount)} remaining to refund"
            )
        conn.execute(
            "INSERT INTO credit_refunds (credit_note_id, amount_cents, method, "
            "reference, refunded_at, actor) VALUES (?, ?, ?, ?, ?, ?)",
            (
                int(note["id"]),
                amount,
                refund_method,
                refund_reference,
                refunded_ts,
                actor_name(actor),
            ),
        )
        new_status = _refresh_note_status(conn, note)
        audit.record(
            conn,
            actor=actor,
            action="credit_note.refund",
            entity="credit_note",
            entity_id=str(note["number"]),
            detail={"amount_cents": amount, "method": refund_method, "status": new_status},
        )
    result = billing_extras.get_credit_note(conn, str(note["number"]))
    result["refunded_now_cents"] = amount
    result["refunded_now_display"] = format_money(amount)
    return result


def void_credit_note(
    conn: sqlite3.Connection,
    number: str,
    *,
    voided_at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Void a credit note that has never been applied or refunded.

    Once any of the credit has moved, the note is part of the money
    trail and stays; issue a correcting invoice instead. The void
    date is stamped on the note: revenue keeps the note in its
    issue month and reverses it in the void month.
    """
    note = billing_extras.note_row(conn, number)
    if note["status"] == "void":
        raise StateError(f"credit note {note['number']} is already void")
    if int(note["applied_cents"]) > 0 or int(note["refunded_cents"]) > 0:
        raise StateError(
            f"credit note {note['number']} has "
            f"{format_money(int(note['applied_cents']))} applied and "
            f"{format_money(int(note['refunded_cents']))} refunded; it cannot be voided"
        )
    voided_ts = void_moment(
        voided_at,
        issued_at=str(note["issued_at"]),
        label="credit note",
        number=str(note["number"]),
    )
    with db.transaction(conn):
        claim = conn.execute(
            "UPDATE credit_notes SET status = 'void', voided_at = ? "
            "WHERE id = ? AND status != 'void' "
            "AND applied_cents = 0 AND refunded_cents = 0",
            (voided_ts, int(note["id"])),
        )
        if claim.rowcount != 1:
            raise StateError(
                f"credit note {note['number']} has been applied or refunded; it cannot be voided"
            )
        audit.record(
            conn,
            actor=actor,
            action="credit_note.void",
            entity="credit_note",
            entity_id=str(note["number"]),
            detail={"amount_cents": int(note["amount_cents"]), "voided_at": voided_ts},
        )
    return billing_extras.get_credit_note(conn, str(note["number"]))
