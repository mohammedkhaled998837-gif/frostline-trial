"""Invoice lifecycle after drafting: issuing, voiding, and payments.

Split out of :mod:`frostline.billing_invoices` (which owns draft
generation, adjustment, and reads); the public names are re-exported
there so callers see one invoice module.

Issuing freezes the due date from the customer's billing terms (a
zero-total invoice is marked paid at once, since nothing can ever be
collected against it). Voiding cancels an unpaid invoice; paid or
part-paid invoices stay, because money already received needs a
refund trail, not a void.

**Overpayment is rejected**, not held as credit. The error states
the exact outstanding balance; a genuine customer credit belongs on
the next invoice as an adjustment line, where it stays visible.
"""

from __future__ import annotations

import calendar
import sqlite3
from typing import Any

from frostline import audit, billing, currency, db
from frostline.billing_invoice_store import settlement_guidance_for_invoice
from frostline.billing_invoices import _invoice_row, _normalize_number, get_invoice
from frostline.billing_rates import require_draft_issuable
from frostline.billing_void_dates import void_moment
from frostline.errors import StateError, ValidationError
from frostline.money import format_money
from frostline.render import row_to_dict
from frostline.timeutil import add_days, format_date, now_ts, parse_date, require_not_future
from frostline.validation import (
    add_filter,
    optional_text,
    require_choice,
    require_limit,
    require_positive_int,
    where_clause,
)

OPEN_STATUSES = ("issued", "overdue")
PAYMENT_METHODS = ("bank", "card", "cash", "check", "credit")

_audit_invoice = audit.entity_recorder("invoice", "invoice")
_audit_payment = audit.entity_recorder("invoice", "payment")


def issue_invoice(
    conn: sqlite3.Connection,
    number: str,
    *,
    issued_at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Issue a draft invoice; due date follows the customer's terms.

    A draft created before its period had finished is refused: its
    amounts are projections, so it must be cancelled and recreated
    for the finished period.
    """
    issued_ts = require_not_future(issued_at, field="issued at") if issued_at else now_ts()
    issued_day = parse_date(issued_ts[:10], field="issued at")
    with db.transaction(conn):
        row = _invoice_row(conn, number)
        if row["status"] != "draft":
            raise StateError(
                f"invoice {row['number']} is {row['status']}; only a draft can be issued"
            )
        require_draft_issuable(
            number=str(row["number"]),
            period_end=str(row["period_end"] or ""),
            created_at=str(row["created_at"]),
        )
        customer = conn.execute(
            "SELECT code, billing_terms_days FROM customers WHERE id = ?", (row["customer_id"],)
        ).fetchone()
        terms = int(customer["billing_terms_days"]) if customer is not None else 30
        due = add_days(issued_day, terms)
        # Freeze the base-currency equivalent at the issue-date FX
        # rate, in this transaction: a missing rate refuses the
        # issue rather than leaving the equivalent unstated.
        currency.snapshot_invoice_currency(
            conn,
            invoice_id=int(row["id"]),
            issued_day=issued_day,
            subtotal_cents=int(row["subtotal_cents"]),
            tax_cents=int(row["tax_cents"]),
        )
        status = "paid" if int(row["total_cents"]) == 0 else "issued"
        conn.execute(
            "UPDATE invoices SET status = ?, issued_at = ?, due_at = ? WHERE id = ?",
            (status, issued_ts, format_date(due), int(row["id"])),
        )
        _audit_invoice(
            conn,
            actor,
            "issue",
            str(row["number"]),
            {"due_at": format_date(due), "total_cents": int(row["total_cents"])},
        )
    return get_invoice(conn, str(row["number"]))


def void_invoice(
    conn: sqlite3.Connection,
    number: str,
    *,
    voided_at: str | None = None,
    confirm: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Void an unpaid invoice. Paid invoices and part-paid invoices
    stay: money already received needs a refund trail, not a void.

    The void date is stamped on the invoice: revenue and statements
    keep the invoice in its issue month and reverse it in the void
    month. A void dated in a month before the current one lands in
    that closed month, so it needs explicit confirmation naming the
    month; without it nothing is recorded.
    """
    with db.transaction(conn):
        row = _invoice_row(conn, number)
        if row["status"] == "void":
            raise StateError(f"invoice {row['number']} is already void")
        if row["status"] == "paid":
            raise StateError(
                f"invoice {row['number']} is paid and cannot be voided; "
                f"{settlement_guidance_for_invoice(conn, row)}"
            )
        voided_ts = void_moment(
            voided_at,
            issued_at=str(row["issued_at"] or ""),
            label="invoice",
            number=str(row["number"]),
        )
        if int(row["paid_cents"]) > 0:
            raise StateError(
                f"invoice {row['number']} has payments of "
                f"{format_money(int(row['paid_cents']))}; refund them before "
                f"voiding, or {settlement_guidance_for_invoice(conn, row)}"
            )
        if not confirm and voided_ts[:7] < now_ts()[:7]:
            month_name = calendar.month_name[int(voided_ts[5:7])]
            raise ValidationError(
                f"voiding invoice {row['number']} at {voided_ts[:10]} would "
                f"record the void in {month_name} {voided_ts[:4]} "
                f"({voided_ts[:7]}), a month that has already closed; "
                f"nothing was recorded. Confirm {month_name} {voided_ts[:4]} "
                "is the intended void month: pass confirm=True (CLI: --yes) "
                "to proceed, or void without --at to record it in the "
                "current month"
            )
        conn.execute(
            "UPDATE invoices SET status = 'void', voided_at = ? WHERE id = ?",
            (voided_ts, int(row["id"])),
        )
        _audit_invoice(
            conn,
            actor,
            "void",
            str(row["number"]),
            {"previous_status": row["status"], "voided_at": voided_ts},
        )
    return get_invoice(conn, str(row["number"]))


def record_payment(
    conn: sqlite3.Connection,
    number: str,
    *,
    amount_cents: int,
    method: str = "bank",
    reference: str = "",
    received_at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Record a payment against an issued or overdue invoice.

    Partial payments are welcome; overpayment is rejected with the
    exact balance so the operator can correct the amount or credit
    the difference on a future invoice.
    """
    amount = require_positive_int(amount_cents, field="payment amount")
    pay_method = require_choice(method, PAYMENT_METHODS, field="payment method")
    pay_reference = optional_text(reference, field="payment reference", max_length=120)
    received_ts = require_not_future(received_at, field="received at") if received_at else now_ts()
    # Balance check inside the transaction: two concurrent payments
    # checked against the same stale balance would both pass, then
    # over-collect while paid_cents lost one of them.
    with db.transaction(conn):
        row = _invoice_row(conn, number)
        if row["status"] not in OPEN_STATUSES:
            raise StateError(
                f"invoice {row['number']} is {row['status']}; "
                "payments can only be recorded against issued or overdue invoices"
            )
        if pay_reference:
            duplicate = conn.execute(
                "SELECT p.id FROM payments p JOIN invoices i ON i.id = p.invoice_id "
                "WHERE p.reference = ? AND i.customer_id = ?",
                (pay_reference, int(row["customer_id"])),
            ).fetchone()
            if duplicate is not None:
                raise ValidationError(
                    f"payment reference {pay_reference} was already recorded "
                    "for this customer; the same transfer cannot be recorded "
                    "twice. Check the reference, or use a different one if "
                    "this is really a separate payment"
                )
        balance = int(row["total_cents"]) - int(row["paid_cents"])
        if amount > balance:
            raise ValidationError(
                f"payment of {format_money(amount)} exceeds the balance of "
                f"{format_money(balance)} on invoice {row['number']}; "
                "record the exact balance or credit the difference on a future invoice"
            )
        cursor = conn.execute(
            "INSERT INTO payments (invoice_id, amount_cents, method, reference, "
            "received_at, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (int(row["id"]), amount, pay_method, pay_reference, received_ts, now_ts()),
        )
        payment_id = int(cursor.lastrowid or 0)
        new_paid = int(row["paid_cents"]) + amount
        new_status = "paid" if new_paid >= int(row["total_cents"]) else str(row["status"])
        conn.execute(
            "UPDATE invoices SET paid_cents = ?, status = ? WHERE id = ?",
            (new_paid, new_status, int(row["id"])),
        )
        _audit_payment(
            conn,
            actor,
            "record",
            str(row["number"]),
            {"amount_cents": amount, "method": pay_method, "status": new_status},
        )
    payment = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
    result = row_to_dict(payment)
    result["invoice_number"] = str(row["number"])
    result["amount_display"] = format_money(amount)
    result["invoice_status"] = new_status
    result["balance_cents"] = int(row["total_cents"]) - new_paid
    result["balance_display"] = format_money(result["balance_cents"])
    return result


def list_payments(
    conn: sqlite3.Connection,
    *,
    invoice_number: str | None = None,
    customer_code: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[object] = []
    add_filter(
        clauses,
        params,
        "invoices.number = ?",
        _normalize_number(invoice_number) if invoice_number is not None else None,
    )
    add_filter(
        clauses,
        params,
        "invoices.customer_id = ?",
        int(billing.get_customer(conn, customer_code)["id"]) if customer_code is not None else None,
    )
    where = where_clause(clauses)
    params.append(require_limit(limit))
    rows = conn.execute(
        "SELECT payments.*, invoices.number AS invoice_number, "  # noqa: S608 - fixed clauses
        "customers.code AS customer_code FROM payments "
        "JOIN invoices ON invoices.id = payments.invoice_id "
        "JOIN customers ON customers.id = invoices.customer_id "
        f"{where} ORDER BY payments.received_at DESC, payments.id DESC LIMIT ?",
        params,
    ).fetchall()
    result = []
    for row in rows:
        entry = row_to_dict(row)
        entry["amount_display"] = format_money(int(row["amount_cents"]))
        result.append(entry)
    return result
