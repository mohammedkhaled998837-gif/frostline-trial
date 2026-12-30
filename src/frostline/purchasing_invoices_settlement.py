"""Supplier invoice lookup, voiding, and payments.

Split from :mod:`frostline.purchasing_invoices` at the settlement
seam; the names are re-exported there so callers keep one import.
Payments accumulate against the invoice and may not exceed its
total; voiding is refused once money has moved.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.purchasing_invoice_common import (
    _invoice_row,
    _invoice_totals,
    _present_invoice,
)
from frostline.purchasing_orders import MAX_LINE_CENTS
from frostline.purchasing_schema import require_purchasing_schema
from frostline.timeutil import format_date, now_ts, today_utc
from frostline.validation import optional_text, require_date, require_positive_int


def get_supplier_invoice(
    conn: sqlite3.Connection, supplier_code: str, invoice_number: str
) -> dict[str, Any]:
    require_purchasing_schema(conn)
    return _present_invoice(conn, _invoice_row(conn, supplier_code, invoice_number))


def void_supplier_invoice(
    conn: sqlite3.Connection,
    supplier_code: str,
    invoice_number: str,
    *,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Void an unpaid supplier invoice. Idempotent once void."""
    require_purchasing_schema(conn)
    cleaned_reason = optional_text(reason, field="void reason")
    with transaction(conn):
        row = _invoice_row(conn, supplier_code, invoice_number)
        if not row["voided_at"]:
            _total, paid = _invoice_totals(conn, int(row["id"]))
            if paid > 0:
                raise StateError(
                    f"invoice {row['invoice_number']} already has payments; it cannot be voided"
                )
            conn.execute(
                "UPDATE supplier_invoices SET voided_at = ?, void_reason = ? WHERE id = ?",
                (now_ts(), cleaned_reason, int(row["id"])),
            )
            audit.record(
                conn,
                actor=actor,
                action="purchasing.invoice.void",
                entity="supplier_invoice",
                entity_id=f"{row['supplier_code']}:{row['invoice_number']}",
                detail={"reason": cleaned_reason},
            )
    return get_supplier_invoice(conn, supplier_code, invoice_number)


def record_supplier_payment(
    conn: sqlite3.Connection,
    supplier_code: str,
    invoice_number: str,
    *,
    amount_cents: int,
    paid_at: str | None = None,
    reference: str = "",
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Pay part or all of a supplier invoice; overpayment is refused."""
    require_purchasing_schema(conn)
    amount = require_positive_int(amount_cents, field="amount_cents")
    if amount > MAX_LINE_CENTS:
        raise ValidationError(f"amount_cents {amount} is implausibly large")
    paid_date = require_date(paid_at, field="paid_at") if paid_at is not None else None
    cleaned_reference = optional_text(reference, field="reference", max_length=100)
    cleaned_note = optional_text(note, field="note")
    with transaction(conn):
        row = _invoice_row(conn, supplier_code, invoice_number)
        if row["voided_at"]:
            raise StateError(f"invoice {row['invoice_number']} is void; it cannot be paid")
        if paid_date is not None and paid_date < require_date(row["issued_at"], field="issued_at"):
            raise ValidationError(
                f"paid_at {format_date(paid_date)} is before the invoice "
                f"issue date {row['issued_at']}"
            )
        total, paid = _invoice_totals(conn, int(row["id"]))
        if paid + amount > total:
            raise ConflictError(
                f"payment of {amount} cents exceeds outstanding {total - paid} cents "
                f"on invoice {row['invoice_number']}"
            )
        conn.execute(
            "INSERT INTO supplier_payments (supplier_invoice_id, paid_at, amount_cents, "
            "reference, note, actor, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                int(row["id"]),
                format_date(paid_date) if paid_date else format_date(today_utc()),
                amount,
                cleaned_reference,
                cleaned_note,
                actor or "",
                now_ts(),
            ),
        )
        audit.record(
            conn,
            actor=actor,
            action="purchasing.invoice.pay",
            entity="supplier_invoice",
            entity_id=f"{row['supplier_code']}:{row['invoice_number']}",
            detail={"amount_cents": amount, "reference": cleaned_reference},
        )
    return get_supplier_invoice(conn, supplier_code, invoice_number)
