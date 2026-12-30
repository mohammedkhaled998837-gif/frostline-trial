"""Reading credit notes back: one note, filtered lists, unapplied sums.

Split from :mod:`frostline.billing_extras` (which owns issuing
credit notes and re-exports these queries) so each module stays
reviewable. The row lookup and shaping the queries build on live
here too, so this module never imports ``billing_extras`` back.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import billing
from frostline.billing_completeness_schema import billing_completeness_present
from frostline.errors import NotFoundError
from frostline.money import format_money
from frostline.render import row_to_dict
from frostline.validation import (
    require_choice,
    require_positive_int,
    require_text,
    where_clause,
)

CREDIT_NOTE_STATUSES = ("open", "partially_applied", "applied", "refunded", "void")


def _normalize_number(number: str) -> str:
    return require_text(number, field="credit note number", max_length=32).upper()


def note_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    """Fetch a credit note by number (any case) or raise NotFoundError."""
    normalized = _normalize_number(number)
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM credit_notes WHERE number = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("credit note", normalized)
    return row


def remaining_cents(row: sqlite3.Row) -> int:
    """Credit still available on a note: amount less applied/refunded."""
    return int(row["amount_cents"]) - int(row["applied_cents"]) - int(row["refunded_cents"])


def credit_note_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """Credit note row enriched with customer, source, and remainders."""
    result = row_to_dict(row)
    customer = conn.execute(
        "SELECT code, name FROM customers WHERE id = ?", (row["customer_id"],)
    ).fetchone()
    invoice = conn.execute(
        "SELECT number FROM invoices WHERE id = ?", (row["invoice_id"],)
    ).fetchone()
    result["customer_code"] = str(customer["code"]) if customer is not None else None
    result["customer_name"] = str(customer["name"]) if customer is not None else None
    result["invoice_number"] = str(invoice["number"]) if invoice is not None else None
    result["remaining_cents"] = remaining_cents(row)
    for field in ("amount_cents", "applied_cents", "refunded_cents", "remaining_cents"):
        result[field.replace("_cents", "_display")] = format_money(int(result[field]))
    result["currency"] = credit_note_currency(conn, int(row["id"]))
    return result


def credit_note_currency(conn: sqlite3.Connection, credit_note_id: int) -> dict[str, Any] | None:
    """A note's currency/FX snapshot, or None when it has none.

    Notes issued before the completeness migration, and notes
    against invoices with no currency record, have no snapshot row;
    both read as ``None`` exactly as a legacy invoice does.
    """
    if not billing_completeness_present(conn):
        return None
    row = conn.execute(
        "SELECT * FROM credit_note_currencies WHERE credit_note_id = ?",
        (require_positive_int(credit_note_id, field="credit note id"),),
    ).fetchone()
    if row is None:
        return None
    result = row_to_dict(row)
    result["amount_base_display"] = format_money(
        int(row["amount_base_cents"]), str(row["base_currency_code"])
    )
    return result


def get_credit_note(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    """One credit note with its credited lines, applications, refunds."""
    row = note_row(conn, number)
    result = credit_note_dict(conn, row)
    result["lines"] = [
        {**row_to_dict(line), "amount_display": format_money(int(line["amount_cents"]))}
        for line in conn.execute(
            "SELECT * FROM credit_note_lines WHERE credit_note_id = ? ORDER BY id",
            (int(row["id"]),),
        )
    ]
    result["applications"] = [
        {**row_to_dict(app), "amount_display": format_money(int(app["amount_cents"]))}
        for app in conn.execute(
            "SELECT credit_applications.*, invoices.number AS invoice_number "
            "FROM credit_applications JOIN invoices "
            "ON invoices.id = credit_applications.invoice_id "
            "WHERE credit_applications.credit_note_id = ? ORDER BY credit_applications.id",
            (int(row["id"]),),
        )
    ]
    result["refunds"] = [
        {**row_to_dict(refund), "amount_display": format_money(int(refund["amount_cents"]))}
        for refund in conn.execute(
            "SELECT * FROM credit_refunds WHERE credit_note_id = ? ORDER BY id",
            (int(row["id"]),),
        )
    ]
    return result


def list_credit_notes(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[object] = []
    if customer_code is not None:
        clauses.append("customer_id = ?")
        params.append(int(billing.get_customer(conn, customer_code)["id"]))
    if status is not None:
        clauses.append("status = ?")
        params.append(require_choice(status, CREDIT_NOTE_STATUSES, field="credit note status"))
    where = where_clause(clauses)
    params.append(require_positive_int(limit, field="limit"))
    rows = conn.execute(
        f"SELECT * FROM credit_notes {where} ORDER BY id DESC LIMIT ?",  # noqa: S608
        params,
    ).fetchall()
    return [credit_note_dict(conn, row) for row in rows]


def unapplied_credit_cents(conn: sqlite3.Connection, customer_code: str) -> int:
    """Credit the warehouse still owes a customer, across live notes."""
    customer = billing.get_customer(conn, customer_code)
    row = conn.execute(
        "SELECT COALESCE(SUM(amount_cents - applied_cents - refunded_cents), 0) AS total "
        "FROM credit_notes WHERE customer_id = ? AND status != 'void'",
        (int(customer["id"]),),
    ).fetchone()
    return int(row["total"])
