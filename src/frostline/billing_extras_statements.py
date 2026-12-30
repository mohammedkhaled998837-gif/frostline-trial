"""Customer statements: the document a customer reconciles against.

A statement shows opening balance, every invoice issued, payment
received, and credit movement in the period, and the closing
balance. The running balance follows invoice receivables exactly --
invoices add, payments (including credit applications, which post
as ``credit`` payments) subtract -- so the closing balance always
equals the customer's open balance at period end. Credit notes
issued and refunds paid do not move that balance by themselves;
they are shown as memo entries, with unapplied credit tracked
alongside, and the statement closes with the net owed after
unapplied credit, which is what the customer must actually pay.

Dunning (overdue escalation) lives in ``billing_extras_dunning``.
The invoice/payment/credit-memo entry builders live in
``billing_statement_entries`` and are re-exported here.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import billing
from frostline.money import format_cents, format_money
from frostline.timeutil import format_date
from frostline.validation import require_period


def _opening_balance(conn: sqlite3.Connection, customer_id: int, start: date) -> int:
    """Receivables at period start: invoices issued before it, less
    payments received before it. Drafts and voids never counted."""
    row = conn.execute(
        "SELECT "
        "(SELECT COALESCE(SUM(total_cents), 0) FROM invoices "
        " WHERE customer_id = ? AND status IN ('issued', 'overdue', 'paid') "
        " AND substr(issued_at, 1, 10) < ?) "
        "- (SELECT COALESCE(SUM(payments.amount_cents), 0) FROM payments "
        "   JOIN invoices ON invoices.id = payments.invoice_id "
        "   WHERE invoices.customer_id = ? "
        "   AND substr(payments.received_at, 1, 10) < ?) AS opening",
        (customer_id, format_date(start), customer_id, format_date(start)),
    ).fetchone()
    return int(row["opening"])


def _unapplied_credit_as_of(conn: sqlite3.Connection, customer_id: int, day: date) -> int:
    """Unapplied credit at end of ``day``, from dated credit events."""
    row = conn.execute(
        "SELECT "
        "(SELECT COALESCE(SUM(amount_cents), 0) FROM credit_notes "
        " WHERE customer_id = ? AND status != 'void' "
        " AND substr(issued_at, 1, 10) <= ?) "
        "- (SELECT COALESCE(SUM(credit_applications.amount_cents), 0) "
        "   FROM credit_applications JOIN credit_notes "
        "   ON credit_notes.id = credit_applications.credit_note_id "
        "   WHERE credit_notes.customer_id = ? AND credit_notes.status != 'void' "
        "   AND substr(credit_applications.applied_at, 1, 10) <= ?) "
        "- (SELECT COALESCE(SUM(credit_refunds.amount_cents), 0) "
        "   FROM credit_refunds JOIN credit_notes "
        "   ON credit_notes.id = credit_refunds.credit_note_id "
        "   WHERE credit_notes.customer_id = ? AND credit_notes.status != 'void' "
        "   AND substr(credit_refunds.refunded_at, 1, 10) <= ?) AS unapplied",
        (
            customer_id,
            format_date(day),
            customer_id,
            format_date(day),
            customer_id,
            format_date(day),
        ),
    ).fetchone()
    return int(row["unapplied"])


def customer_statement(
    conn: sqlite3.Connection,
    customer_code: str,
    *,
    period_start: str,
    period_end: str,
) -> dict[str, Any]:
    """Period statement with a running balance per entry.

    Entries are ordered by date, then by kind (invoices before
    payments on the same day, so the balance never dips negative on
    paper for a same-day payment), then by document number.
    """
    customer = billing.get_customer(conn, customer_code)
    customer_id = int(customer["id"])
    start, end = require_period(period_start, period_end)
    opening = _opening_balance(conn, customer_id, start)
    raw_entries = [
        *_invoice_entries(conn, customer_id, start, end),
        *_payment_entries(conn, customer_id, start, end),
        *_credit_memo_entries(conn, customer_id, start, end),
    ]
    kind_order = {
        "invoice": 0,
        "credit_note": 1,
        "payment": 2,
        "credit_application": 2,
        "credit_refund": 3,
    }
    raw_entries.sort(key=lambda e: (e["date"], kind_order[e["kind"]], e["reference"]))
    balance = opening
    entries: list[dict[str, Any]] = []
    for entry in raw_entries:
        balance += int(entry["balance_effect_cents"])
        entries.append(
            {
                **entry,
                "amount_display": format_money(int(entry["amount_cents"])),
                "running_balance_cents": balance,
                "running_balance_display": format_money(balance),
            }
        )
    unapplied_end = _unapplied_credit_as_of(conn, customer_id, end)
    invoiced = sum(e["amount_cents"] for e in entries if e["kind"] == "invoice")
    paid = -sum(
        e["amount_cents"] for e in entries if e["kind"] in ("payment", "credit_application")
    )
    return {
        "customer_code": customer["code"],
        "customer_name": customer["name"],
        "customer_email": customer["email"],
        "period_start": format_date(start),
        "period_end": format_date(end),
        "opening_balance_cents": opening,
        "opening_balance_display": format_money(opening),
        "invoiced_cents": invoiced,
        "paid_cents": paid,
        "closing_balance_cents": balance,
        "closing_balance_display": format_money(balance),
        "unapplied_credit_cents": unapplied_end,
        "unapplied_credit_display": format_money(unapplied_end),
        "net_owed_cents": balance - unapplied_end,
        "net_owed_display": format_money(balance - unapplied_end),
        "entries": entries,
    }


def render_statement_text(statement: dict[str, Any]) -> str:
    """Plain-text statement suitable for emailing to the customer."""
    lines = [
        f"Statement for {statement['customer_name']} ({statement['customer_code']})",
        f"Period: {statement['period_start']} to {statement['period_end']}",
        "",
        f"{'Date':<12}{'Description':<58}{'Amount':>14}{'Balance':>14}",
        "-" * 98,
        f"{'':<12}{'Opening balance':<58}{'':>14}"
        f"{format_cents(int(statement['opening_balance_cents'])):>14}",
    ]
    for entry in statement["entries"]:
        description = str(entry["description"])
        if len(description) > 56:
            description = description[:53] + "..."
        lines.append(
            f"{entry['date']:<12}{description:<58}"
            f"{format_cents(int(entry['amount_cents'])):>14}"
            f"{format_cents(int(entry['running_balance_cents'])):>14}"
        )
    lines.append("-" * 98)
    lines.append(
        f"{'':<12}{'Closing balance':<58}{'':>14}"
        f"{format_cents(int(statement['closing_balance_cents'])):>14}"
    )
    if int(statement["unapplied_credit_cents"]) > 0:
        lines.append(
            f"{'':<12}{'Less unapplied credit':<58}{'':>14}"
            f"{format_cents(-int(statement['unapplied_credit_cents'])):>14}"
        )
        lines.append(
            f"{'':<12}{'Net amount owed':<58}{'':>14}"
            f"{format_cents(int(statement['net_owed_cents'])):>14}"
        )
    lines.append("")
    lines.append("Amounts in USD. Please quote invoice numbers with your payment.")
    return "\n".join(lines) + "\n"


# Entry builders live in ``billing_statement_entries`` (split for
# size); re-exported here so existing imports keep working.
from frostline.billing_statement_entries import (  # noqa: E402
    _credit_memo_entries,
    _invoice_entries,
    _payment_entries,
)
