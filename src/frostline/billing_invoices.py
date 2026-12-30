"""Invoices: draft generation and reads. Adjustment lives in
``billing_invoices_adjustments`` and issuing, voiding, and payments
in ``billing_invoice_lifecycle`` (split for size); both are
re-exported here. Balances, aging, revenue, and the overdue sweep
live in ``billing_reports``.

Invoice lifecycle: ``draft`` (adjustable) -> ``issued`` (payable, due
after the customer's billing terms) -> ``paid`` once payments cover
the total, with ``overdue`` marking issued invoices past their due
date and ``void`` cancelling an unpaid invoice. A zero-total invoice
is marked paid the moment it is issued, since nothing can ever be
collected against it.

One deliberate policy: the schema has no tax-rate column on
invoices, so the rate card and tax rate used at generation are kept
in ``settings`` under ``invoice:<number>:tax_rate_bps`` (and
``:rate_card_id``). That lets a draft adjustment recompute tax at
the original rate instead of guessing from whatever card is current
later.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import billing, currency, db, tax
from frostline.billing_invoice_store import (
    persist_draft_invoice,
    require_billable_no_overlap,
)
from frostline.billing_rates import require_period_ended
from frostline.errors import NotFoundError
from frostline.money import format_money
from frostline.render import row_to_dict
from frostline.validation import (
    add_filter,
    choice_clause,
    require_limit,
    require_non_negative_int,
    require_text,
    where_clause,
)

INVOICE_STATUSES = ("draft", "issued", "paid", "overdue", "void")


def _normalize_number(number: str) -> str:
    return require_text(number, field="invoice number", max_length=32).upper()


def _invoice_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = _normalize_number(number)
    row = db.fetch_one(conn, "SELECT * FROM invoices WHERE number = ?", (normalized,))
    if row is None:
        raise NotFoundError("invoice", normalized)
    return row


def _stored_tax_bps(conn: sqlite3.Connection, number: str) -> int | None:
    raw = db.get_setting(conn, f"invoice:{number}:tax_rate_bps")
    return int(raw) if raw.isdigit() else None


def invoice_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """Invoice row enriched with customer, balance, and money strings."""
    result = row_to_dict(row)
    customer = db.fetch_one(
        conn, "SELECT code, name FROM customers WHERE id = ?", (row["customer_id"],)
    )
    result["customer_code"] = str(customer["code"]) if customer is not None else None
    result["customer_name"] = str(customer["name"]) if customer is not None else None
    balance = int(row["total_cents"]) - int(row["paid_cents"])
    result["balance_cents"] = balance
    result["tax_rate_bps"] = _stored_tax_bps(conn, str(row["number"]))
    for field in ("subtotal_cents", "tax_cents", "total_cents", "paid_cents"):
        result[field.replace("_cents", "_display")] = format_money(int(row[field]))
    result["balance_display"] = format_money(balance)
    return result


def _lines(conn: sqlite3.Connection, invoice_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM invoice_lines WHERE invoice_id = ? ORDER BY id", (invoice_id,)
    ).fetchall()
    lines = []
    for row in rows:
        line = row_to_dict(row)
        line["amount_display"] = format_money(int(row["amount_cents"]))
        line["unit_display"] = format_money(int(row["unit_cents"]))
        lines.append(line)
    return lines


def get_invoice(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    """One invoice with its lines and payment summary."""
    row = _invoice_row(conn, number)
    result = invoice_dict(conn, row)
    result["lines"] = _lines(conn, int(row["id"]))
    breakdown = tax.invoice_breakdown(conn, int(row["id"]))
    result["tax_breakdown"] = breakdown
    result["tax_jurisdiction_code"] = breakdown[0]["jurisdiction_code"] if breakdown else None
    result["tax_exempt"] = bool(breakdown) and all(
        entry["source"] == "exempt" for entry in breakdown
    )
    payments = list_payments(conn, invoice_number=str(row["number"]))
    result["payments"] = payments
    result["currency"] = currency.invoice_currency(conn, int(row["id"]))
    return result


def list_invoices(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[object] = []
    add_filter(
        clauses,
        params,
        "customer_id = ?",
        int(billing.get_customer(conn, customer_code)["id"]) if customer_code is not None else None,
    )
    choice_clause(clauses, params, "status", status, INVOICE_STATUSES, field="invoice status")
    where = where_clause(clauses)
    params.extend([require_limit(limit), require_non_negative_int(offset, field="offset")])
    rows = conn.execute(
        f"SELECT * FROM invoices {where} ORDER BY id DESC LIMIT ? OFFSET ?",  # noqa: S608
        params,
    ).fetchall()
    return [invoice_dict(conn, row) for row in rows]


def generate_invoice(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    period_start: str,
    period_end: str,
    rate_card_id: int | None = None,
    force: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Build a draft invoice for a customer and period.

    Refuses to overlap a non-void invoice for the same customer
    (``force`` overrides, for deliberate re-billing after a voided or
    corrected run) and refuses an empty period with nothing billable,
    which is almost always a wrong date or wrong customer. A period
    that is not finished yet (ending today or later) is refused
    outright, ``force`` included: an invoice is only for a finished
    period.
    """
    require_period_ended(period_start, period_end)
    # Pricing, the overlap guard, and persistence share one
    # transaction: checking overlap first and inserting later would
    # let two concurrent generators both pass and double-bill.
    with db.transaction(conn):
        customer = billing.get_customer(conn, customer_code)
        preview = billing.preview_charges(
            conn,
            customer_code=customer_code,
            period_start=period_start,
            period_end=period_end,
            rate_card_id=rate_card_id,
        )
        require_billable_no_overlap(conn, customer, preview, force=force)
        settings = [("invoice:{number}:rate_card_id", str(preview["rate_card_id"]))]
        if preview["tax_rate_bps"] is not None:
            settings.append(("invoice:{number}:tax_rate_bps", str(preview["tax_rate_bps"])))
        number = persist_draft_invoice(
            conn,
            customer=customer,
            preview=preview,
            settings=settings,
            audit_action="invoice.generate",
            audit_detail={
                "customer_code": customer["code"],
                "period_start": preview["period_start"],
                "period_end": preview["period_end"],
                "total_cents": preview["total_cents"],
                "rate_card_id": preview["rate_card_id"],
            },
            actor=actor,
        )
    return get_invoice(conn, number)


# Adjustment lives in billing_invoices_adjustments and issuing,
# voiding, and payments in billing_invoice_lifecycle (split for
# size); both import helpers such as _invoice_row and get_invoice
# from this module, so the re-exports have to come after those
# definitions.
from frostline.billing_invoice_lifecycle import (  # noqa: E402
    OPEN_STATUSES,
    PAYMENT_METHODS,
    issue_invoice,
    list_payments,
    record_payment,
    void_invoice,
)
from frostline.billing_invoices_adjustments import (  # noqa: E402
    _audit,  # noqa: F401
    _recompute_totals,  # noqa: F401
    add_adjustment,
)

__all__ = [
    "INVOICE_STATUSES",
    "OPEN_STATUSES",
    "PAYMENT_METHODS",
    "add_adjustment",
    "generate_invoice",
    "get_invoice",
    "invoice_dict",
    "issue_invoice",
    "list_invoices",
    "list_payments",
    "record_payment",
    "void_invoice",
]
