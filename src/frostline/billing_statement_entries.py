"""Statement entry builders: invoice, payment, and credit memo rows.

Split from :mod:`frostline.billing_extras_statements`, which keeps
the opening/unapplied balances, statement assembly, and text
rendering and re-exports these builders so callers see one
statements module.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.billing_completeness_schema import billing_completeness_present
from frostline.billing_void_dates import CREDIT_NOTE_VOIDED_AT_SQL, INVOICE_VOIDED_AT_SQL
from frostline.timeutil import format_date


def _invoice_entries(
    conn: sqlite3.Connection, customer_id: int, start: date, end: date
) -> list[dict[str, Any]]:
    return [
        {
            "date": str(row["day"]),
            "kind": "invoice",
            "reference": str(row["number"]),
            "description": f"Invoice {row['number']} (due {row['due_at']})",
            "amount_cents": int(row["total_cents"]),
            "balance_effect_cents": int(row["total_cents"]),
        }
        for row in conn.execute(
            "SELECT number, total_cents, substr(issued_at, 1, 10) AS day, due_at "  # noqa: S608 - fixed void-date expression
            "FROM invoices WHERE customer_id = ? "
            "AND (status IN ('issued', 'overdue', 'paid') "
            f"OR (status = 'void' AND ({INVOICE_VOIDED_AT_SQL}) IS NOT NULL)) "
            "AND issued_at != '' "
            "AND substr(issued_at, 1, 10) BETWEEN ? AND ? ORDER BY day, number",
            (customer_id, format_date(start), format_date(end)),
        )
    ]


def _void_entries(
    conn: sqlite3.Connection, customer_id: int, start: date, end: date
) -> list[dict[str, Any]]:
    """Invoice void reversals in the month the void happened.

    The invoice itself stays in its issue month (see
    ``_invoice_entries``), so a voided invoice shows as two lines
    and rerunning an old statement never rewrites that month.
    """
    return [
        {
            "date": str(row["day"]),
            "kind": "invoice_void",
            "reference": str(row["number"]),
            "description": f"Invoice {row['number']} voided",
            "amount_cents": -int(row["total_cents"]),
            "balance_effect_cents": -int(row["total_cents"]),
        }
        for row in conn.execute(
            "SELECT invoices.number, invoices.total_cents, "  # noqa: S608 - fixed void-date expression
            f"substr(({INVOICE_VOIDED_AT_SQL}), 1, 10) AS day "
            "FROM invoices WHERE invoices.customer_id = ? "
            "AND invoices.status = 'void' AND invoices.issued_at != '' "
            f"AND substr(({INVOICE_VOIDED_AT_SQL}), 1, 10) BETWEEN ? AND ? "
            "ORDER BY day, invoices.number",
            (customer_id, format_date(start), format_date(end)),
        )
    ]


def _payment_entries(
    conn: sqlite3.Connection, customer_id: int, start: date, end: date
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for row in conn.execute(
        "SELECT payments.amount_cents, payments.method, payments.reference, "
        "substr(payments.received_at, 1, 10) AS day, invoices.number AS invoice_number "
        "FROM payments JOIN invoices ON invoices.id = payments.invoice_id "
        "WHERE invoices.customer_id = ? "
        "AND substr(payments.received_at, 1, 10) BETWEEN ? AND ? "
        "ORDER BY day, payments.id",
        (customer_id, format_date(start), format_date(end)),
    ):
        is_credit = str(row["method"]) == "credit"
        label = (
            f"Credit applied from {row['reference']} to invoice {row['invoice_number']}"
            if is_credit
            else f"Payment ({row['method']}) for invoice {row['invoice_number']}"
            + (f", ref {row['reference']}" if row["reference"] else "")
        )
        entries.append(
            {
                "date": str(row["day"]),
                "kind": "credit_application" if is_credit else "payment",
                "reference": str(row["reference"] or row["invoice_number"]),
                "description": label,
                "amount_cents": -int(row["amount_cents"]),
                "balance_effect_cents": -int(row["amount_cents"]),
            }
        )
    return entries


def _credit_memo_entries(
    conn: sqlite3.Connection, customer_id: int, start: date, end: date
) -> list[dict[str, Any]]:
    """Credit notes issued and refunds paid: memo entries that do not
    move the receivables balance by themselves."""
    # The currency snapshot joins only when its table exists; notes
    # without one (legacy, or base currency throughout) keep the
    # plain memo shape they have always had.
    snapshot_join = (
        "LEFT JOIN credit_note_currencies "
        "ON credit_note_currencies.credit_note_id = credit_notes.id "
        if billing_completeness_present(conn)
        else ""
    )
    snapshot_columns = (
        ", credit_note_currencies.currency_code AS currency_code, "
        "credit_note_currencies.base_currency_code AS base_currency_code, "
        "credit_note_currencies.amount_base_cents AS amount_base_cents "
        if snapshot_join
        else ", NULL AS currency_code, NULL AS base_currency_code, NULL AS amount_base_cents "
    )
    entries = []
    for row in conn.execute(
        "SELECT credit_notes.number, credit_notes.amount_cents, credit_notes.reason, "
        "substr(credit_notes.issued_at, 1, 10) AS day, invoices.number AS invoice_number"
        f"{snapshot_columns}"
        "FROM credit_notes JOIN invoices ON invoices.id = credit_notes.invoice_id "
        f"{snapshot_join}"
        "WHERE credit_notes.customer_id = ? "
        "AND (credit_notes.status != 'void' "
        f"OR ({CREDIT_NOTE_VOIDED_AT_SQL}) IS NOT NULL) "
        "AND substr(credit_notes.issued_at, 1, 10) BETWEEN ? AND ? "
        "ORDER BY day, credit_notes.number",
        (customer_id, format_date(start), format_date(end)),
    ):
        entry: dict[str, Any] = {
            "date": str(row["day"]),
            "kind": "credit_note",
            "reference": str(row["number"]),
            "description": (
                f"Credit note {row['number']} against invoice "
                f"{row['invoice_number']}: {row['reason']}"
            ),
            "amount_cents": -int(row["amount_cents"]),
            "balance_effect_cents": 0,
        }
        if row["currency_code"] is not None:
            entry["currency_code"] = str(row["currency_code"])
            entry["base_currency_code"] = str(row["base_currency_code"])
            entry["amount_base_cents"] = -int(row["amount_base_cents"])
        entries.append(entry)
    entries.extend(
        {
            "date": str(row["day"]),
            "kind": "credit_refund",
            "reference": str(row["note_number"]),
            "description": f"Credit refunded ({row['method']}) from {row['note_number']}",
            "amount_cents": int(row["amount_cents"]),
            "balance_effect_cents": 0,
        }
        for row in conn.execute(
            "SELECT credit_refunds.amount_cents, credit_refunds.method, "
            "substr(credit_refunds.refunded_at, 1, 10) AS day, "
            "credit_notes.number AS note_number "
            "FROM credit_refunds JOIN credit_notes "
            "ON credit_notes.id = credit_refunds.credit_note_id "
            "WHERE credit_notes.customer_id = ? AND credit_notes.status != 'void' "
            "AND substr(credit_refunds.refunded_at, 1, 10) BETWEEN ? AND ? "
            "ORDER BY day, credit_refunds.id",
            (customer_id, format_date(start), format_date(end)),
        )
    )
    # A voided note stays in its issue month above and reverses
    # here in its void month, like a voided invoice.
    entries.extend(
        {
            "date": str(row["day"]),
            "kind": "credit_note_void",
            "reference": str(row["number"]),
            "description": f"Credit note {row['number']} voided",
            "amount_cents": int(row["amount_cents"]),
            "balance_effect_cents": 0,
        }
        for row in conn.execute(
            "SELECT credit_notes.number, credit_notes.amount_cents, "  # noqa: S608 - fixed void-date expression
            f"substr(({CREDIT_NOTE_VOIDED_AT_SQL}), 1, 10) AS day "
            "FROM credit_notes WHERE credit_notes.customer_id = ? "
            "AND credit_notes.status = 'void' "
            f"AND substr(({CREDIT_NOTE_VOIDED_AT_SQL}), 1, 10) BETWEEN ? AND ? "
            "ORDER BY day, credit_notes.number",
            (customer_id, format_date(start), format_date(end)),
        )
    )
    return entries
