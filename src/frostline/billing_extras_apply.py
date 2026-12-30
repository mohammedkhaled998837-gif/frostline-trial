"""Spending credit: apply it to an invoice, refund it, or void it.

Applying credit posts a ``credit`` payment against the target
invoice in the same transaction as the application record, so every
balance and aging view moves at once. Refunding settles the
warehouse's debt to the customer in cash without touching any
invoice. Voiding is only for notes that were never touched; once
credit has moved, the note is part of the money trail. Refunding
and voiding live in :mod:`frostline.billing_extras_settle` and the
position views netting unapplied credit against balances live in
:mod:`frostline.billing_extras_position`; both are re-exported here.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, billing_extras, db
from frostline.errors import StateError, ValidationError
from frostline.money import format_money
from frostline.timeutil import now_ts, require_not_future
from frostline.validation import actor_name, require_positive_int


def apply_credit(
    conn: sqlite3.Connection,
    number: str,
    invoice_number: str,
    *,
    amount_cents: int | None = None,
    applied_at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Apply credit to an open invoice of the same customer.

    With no amount, applies as much as both sides allow (the smaller
    of the credit remainder and the invoice balance). Posts a
    ``credit`` payment so balances and aging move immediately.
    """
    note = billing_extras.note_row(conn, number)
    if note["status"] == "void":
        raise StateError(f"credit note {note['number']} is void and cannot be applied")
    remaining = billing_extras.remaining_cents(note)
    if remaining <= 0:
        raise StateError(f"credit note {note['number']} has no credit remaining")
    invoice = billing_extras.invoice_row(conn, invoice_number)
    if int(invoice["customer_id"]) != int(note["customer_id"]):
        raise ValidationError(
            f"invoice {invoice['number']} belongs to a different customer than "
            f"credit note {note['number']}; credit cannot move between customers"
        )
    if invoice["status"] not in ("issued", "overdue"):
        raise StateError(
            f"invoice {invoice['number']} is {invoice['status']}; "
            "credit can only be applied to issued or overdue invoices"
        )
    balance = int(invoice["total_cents"]) - int(invoice["paid_cents"])
    amount = (
        min(remaining, balance)
        if amount_cents is None
        else require_positive_int(amount_cents, field="credit amount")
    )
    if amount > remaining:
        raise ValidationError(
            f"applying {format_money(amount)} exceeds the "
            f"{format_money(remaining)} remaining on credit note {note['number']}"
        )
    if amount > balance:
        raise ValidationError(
            f"applying {format_money(amount)} exceeds the balance of "
            f"{format_money(balance)} on invoice {invoice['number']}"
        )
    applied_ts = require_not_future(applied_at, field="applied at") if applied_at else now_ts()
    with db.transaction(conn):
        # Claim the credit and the invoice balance with guarded,
        # relative updates first: the checks above read state a
        # concurrent application may have spent since, and absolute
        # writes computed from that read would spend the note twice.
        claim = conn.execute(
            "UPDATE credit_notes SET applied_cents = applied_cents + ? "
            "WHERE id = ? AND status != 'void' "
            "AND applied_cents + refunded_cents + ? <= amount_cents",
            (amount, int(note["id"]), amount),
        )
        if claim.rowcount != 1:
            raise StateError(
                f"credit note {note['number']} no longer has "
                f"{format_money(amount)} remaining to apply"
            )
        invoice_claim = conn.execute(
            "UPDATE invoices SET paid_cents = paid_cents + ? "
            "WHERE id = ? AND status IN ('issued', 'overdue') "
            "AND paid_cents + ? <= total_cents",
            (amount, int(invoice["id"]), amount),
        )
        if invoice_claim.rowcount != 1:
            raise StateError(
                f"invoice {invoice['number']} no longer has a balance of "
                f"{format_money(amount)} to apply credit against"
            )
        cursor = conn.execute(
            "INSERT INTO payments (invoice_id, amount_cents, method, reference, "
            "received_at, created_at) VALUES (?, ?, 'credit', ?, ?, ?)",
            (int(invoice["id"]), amount, str(note["number"]), applied_ts, now_ts()),
        )
        payment_id = int(cursor.lastrowid or 0)
        conn.execute(
            "INSERT INTO credit_applications (credit_note_id, invoice_id, payment_id, "
            "amount_cents, applied_at, actor) VALUES (?, ?, ?, ?, ?, ?)",
            (
                int(note["id"]),
                int(invoice["id"]),
                payment_id,
                amount,
                applied_ts,
                actor_name(actor),
            ),
        )
        _refresh_note_status(conn, note)
        fresh_invoice = billing_extras.invoice_row(conn, str(invoice["number"]))
        new_paid = int(fresh_invoice["paid_cents"])
        invoice_status = (
            "paid" if new_paid >= int(fresh_invoice["total_cents"]) else fresh_invoice["status"]
        )
        conn.execute(
            "UPDATE invoices SET status = ? WHERE id = ?",
            (invoice_status, int(invoice["id"])),
        )
        audit.record(
            conn,
            actor=actor,
            action="credit_note.apply",
            entity="credit_note",
            entity_id=str(note["number"]),
            detail={
                "invoice_number": str(invoice["number"]),
                "amount_cents": amount,
                "invoice_status": invoice_status,
            },
        )
    result = billing_extras.get_credit_note(conn, str(note["number"]))
    result["applied_now_cents"] = amount
    result["applied_now_display"] = format_money(amount)
    result["invoice_number_applied"] = str(invoice["number"])
    result["invoice_status"] = invoice_status
    result["invoice_balance_cents"] = int(invoice["total_cents"]) - new_paid
    return result


from frostline.billing_extras_position import (  # noqa: E402
    aging_with_credit as aging_with_credit,  # noqa: PLC0414
)
from frostline.billing_extras_position import (  # noqa: E402
    customer_position as customer_position,  # noqa: PLC0414
)
from frostline.billing_extras_settle import _refresh_note_status  # noqa: E402
from frostline.billing_extras_settle import refund_credit as refund_credit  # noqa: E402, PLC0414
from frostline.billing_extras_settle import (  # noqa: E402
    void_credit_note as void_credit_note,  # noqa: PLC0414
)
