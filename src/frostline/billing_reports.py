"""Billing reports: balances, aging, revenue, and overdue handling.

Except for the overdue sweep, these reports never change state.
Balances count issued and overdue
invoices as owed (drafts are shown separately, voids and paid
invoices not at all). Aging buckets open balances by days past the
due date. Revenue is recognized on issue, before tax, with tax
reported alongside, and a void or credit note reverses in the
month it happens, so a closed month never changes; see
``billing_invoices`` for the lifecycle.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from typing import Any

from frostline import audit, billing, billing_invoices, db
from frostline.billing_void_dates import CREDIT_NOTE_VOIDED_AT_SQL, INVOICE_VOIDED_AT_SQL
from frostline.errors import ValidationError
from frostline.money import format_money
from frostline.timeutil import days_between, format_date, parse_date, today_utc
from frostline.validation import AGING_BUCKETS, aging_bucket

_audit_invoice = audit.entity_recorder("invoice", "invoice")


def _as_of(as_of: str | None) -> date:
    return parse_date(as_of, field="as of") if as_of else today_utc()


def customer_balance(conn: sqlite3.Connection, customer_code: str) -> dict[str, Any]:
    """What a customer owes right now, against their credit limit.

    Overdue is judged by the due date, not by whether the nightly
    sweep has already flipped the stored status: an issued invoice
    past its due date is overdue this morning either way, exactly as
    the overdue list and dunning already judge it.
    """
    customer = billing.get_customer(conn, customer_code)
    row = conn.execute(
        "SELECT "
        "COALESCE(SUM(CASE WHEN status IN ('issued', 'overdue') "
        "THEN total_cents - paid_cents ELSE 0 END), 0) AS open_balance, "
        "COALESCE(SUM(CASE WHEN status = 'overdue' "
        "OR (status = 'issued' AND due_at != '' AND due_at < ?) "
        "THEN total_cents - paid_cents ELSE 0 END), 0) AS overdue_balance, "
        "COALESCE(SUM(CASE WHEN status = 'draft' THEN total_cents ELSE 0 END), 0) "
        "AS draft_total, "
        "COALESCE(SUM(CASE WHEN status IN ('issued', 'overdue') THEN 1 ELSE 0 END), 0) "
        "AS open_invoices "
        "FROM invoices WHERE customer_id = ?",
        (format_date(today_utc()), int(customer["id"])),
    ).fetchone()
    open_balance = int(row["open_balance"])
    credit_limit = int(customer["credit_limit_cents"])
    return {
        "customer_code": customer["code"],
        "customer_name": customer["name"],
        "open_invoices": int(row["open_invoices"]),
        "open_balance_cents": open_balance,
        "overdue_balance_cents": int(row["overdue_balance"]),
        "draft_total_cents": int(row["draft_total"]),
        "credit_limit_cents": credit_limit,
        "over_credit_limit": credit_limit > 0 and open_balance > credit_limit,
        "open_balance_display": format_money(open_balance),
        "overdue_balance_display": format_money(int(row["overdue_balance"])),
        "draft_total_display": format_money(int(row["draft_total"])),
        "credit_limit_display": format_money(credit_limit),
    }


def balances(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Balances for every customer with any invoice activity."""
    codes = conn.execute(
        "SELECT DISTINCT customers.code FROM customers "
        "JOIN invoices ON invoices.customer_id = customers.id ORDER BY customers.code"
    ).fetchall()
    return [customer_balance(conn, str(row["code"])) for row in codes]


def aging_report(conn: sqlite3.Connection, *, as_of: str | None = None) -> dict[str, Any]:
    """Open balances bucketed by how far past due they are."""
    day = _as_of(as_of)
    rows = conn.execute(
        "SELECT invoices.*, customers.code AS customer_code FROM invoices "
        "JOIN customers ON customers.id = invoices.customer_id "
        "WHERE invoices.status IN ('issued', 'overdue') "
        "AND invoices.total_cents > invoices.paid_cents ORDER BY customers.code"
    ).fetchall()
    per_customer: dict[str, dict[str, Any]] = {}
    totals: dict[str, int] = dict.fromkeys(AGING_BUCKETS, 0)
    for row in rows:
        balance = int(row["total_cents"]) - int(row["paid_cents"])
        due_text = str(row["due_at"])
        days = days_between(parse_date(due_text, field="due at"), day) if due_text else 0
        bucket = aging_bucket(days)
        entry = per_customer.setdefault(
            str(row["customer_code"]),
            {
                "customer_code": str(row["customer_code"]),
                **dict.fromkeys(AGING_BUCKETS, 0),
                "total_cents": 0,
                "open_invoices": 0,
            },
        )
        entry[bucket] += balance
        entry["total_cents"] += balance
        entry["open_invoices"] += 1
        totals[bucket] += balance
    customers = []
    for entry in per_customer.values():
        entry["total_display"] = format_money(int(entry["total_cents"]))
        customers.append(entry)
    grand_total = sum(totals.values())
    return {
        "as_of": format_date(day),
        "customers": customers,
        "totals": {
            **totals,
            "total_cents": grand_total,
            "total_display": format_money(grand_total),
        },
    }


def _validate_month(text: str, *, field: str) -> str:
    cleaned = text.strip()
    if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", cleaned) is None:
        raise ValidationError(f"{field} must be a month like 2026-12, got {text!r}")
    return cleaned


def revenue_summary(
    conn: sqlite3.Connection,
    *,
    from_month: str | None = None,
    to_month: str | None = None,
) -> dict[str, Any]:
    """Issued revenue by month and charge kind, before tax.

    A document counts in the month it was issued and reverses in
    the month it was voided, never by its status today: voiding an
    invoice in January does not erase it from a closed December,
    and the same holds for quantity and tax. A credit note reverses
    revenue in its issue month as a ``credit_note`` line, and
    voiding the note reverses that in the void month. Credit notes
    carry no net/tax split, so the full note amount reverses
    revenue and tax is not adjusted; the report states this in
    ``credit_note_tax_note`` instead of guessing a split. A void
    with no recorded date (no ``voided_at``, no audit void line)
    cannot be placed in a month, so such a document stays out
    entirely rather than inventing one.
    """
    first = _validate_month(from_month, field="from month") if from_month is not None else None
    last = _validate_month(to_month, field="to month") if to_month is not None else None
    if first is not None and last is not None and first > last:
        raise ValidationError(f"from month {from_month} is after to month {to_month}")

    def month_filter(column: str) -> tuple[str, list[object]]:
        clauses: list[str] = []
        values: list[object] = []
        if first is not None:
            clauses.append(f"substr({column}, 1, 7) >= ?")
            values.append(first)
        if last is not None:
            clauses.append(f"substr({column}, 1, 7) <= ?")
            values.append(last)
        return ((" AND " + " AND ".join(clauses)) if clauses else ""), values

    issued_filter, issued_params = month_filter("invoices.issued_at")
    invoice_void_filter, invoice_void_params = month_filter(f"({INVOICE_VOIDED_AT_SQL})")
    credit_filter, credit_params = month_filter("credit_notes.issued_at")
    credit_void_filter, credit_void_params = month_filter(f"({CREDIT_NOTE_VOIDED_AT_SQL})")
    # An invoice counts on issue unless it is void with no void
    # date; a dated void also reverses below. Drafts never count:
    # they have no issue date.
    counted = (
        "(invoices.status IN ('issued', 'paid', 'overdue') "
        f"OR (invoices.status = 'void' AND ({INVOICE_VOIDED_AT_SQL}) IS NOT NULL))"
    )
    rows = conn.execute(
        "SELECT month, kind, SUM(amount_cents) AS amount_cents, "  # noqa: S608
        "SUM(qty_units) AS qty_units FROM ("
        "SELECT substr(invoices.issued_at, 1, 7) AS month, invoice_lines.kind, "
        "invoice_lines.amount_cents, invoice_lines.qty_units "
        "FROM invoice_lines JOIN invoices ON invoices.id = invoice_lines.invoice_id "
        f"WHERE {counted} AND invoices.issued_at != ''{issued_filter} "
        "UNION ALL "
        f"SELECT substr(({INVOICE_VOIDED_AT_SQL}), 1, 7), invoice_lines.kind, "
        "-invoice_lines.amount_cents, -invoice_lines.qty_units "
        "FROM invoice_lines JOIN invoices ON invoices.id = invoice_lines.invoice_id "
        "WHERE invoices.status = 'void' AND invoices.issued_at != '' "
        f"AND ({INVOICE_VOIDED_AT_SQL}) IS NOT NULL{invoice_void_filter} "
        "UNION ALL "
        "SELECT substr(credit_notes.issued_at, 1, 7), 'credit_note', "
        "-credit_notes.amount_cents, 0 "
        "FROM credit_notes "
        "WHERE (credit_notes.status != 'void' "
        f"OR ({CREDIT_NOTE_VOIDED_AT_SQL}) IS NOT NULL){credit_filter} "
        "UNION ALL "
        f"SELECT substr(({CREDIT_NOTE_VOIDED_AT_SQL}), 1, 7), 'credit_note', "
        "credit_notes.amount_cents, 0 "
        "FROM credit_notes WHERE credit_notes.status = 'void' "
        f"AND ({CREDIT_NOTE_VOIDED_AT_SQL}) IS NOT NULL{credit_void_filter}) "
        "GROUP BY month, kind ORDER BY month, kind",
        [*issued_params, *invoice_void_params, *credit_params, *credit_void_params],
    ).fetchall()
    tax_row = conn.execute(
        "SELECT COALESCE(SUM(tax), 0) AS tax FROM ("  # noqa: S608
        "SELECT invoices.tax_cents AS tax FROM invoices "
        f"WHERE {counted} AND invoices.issued_at != ''{issued_filter} "
        "UNION ALL "
        "SELECT -invoices.tax_cents FROM invoices "
        "WHERE invoices.status = 'void' AND invoices.issued_at != '' "
        f"AND ({INVOICE_VOIDED_AT_SQL}) IS NOT NULL{invoice_void_filter})",
        [*issued_params, *invoice_void_params],
    ).fetchone()
    result_rows = []
    by_kind: dict[str, int] = {}
    for row in rows:
        amount = int(row["amount_cents"])
        by_kind[str(row["kind"])] = by_kind.get(str(row["kind"]), 0) + amount
        result_rows.append(
            {
                "month": row["month"],
                "kind": row["kind"],
                "qty_units": int(row["qty_units"]),
                "amount_cents": amount,
                "amount_display": format_money(amount),
            }
        )
    total = sum(by_kind.values())
    return {
        "rows": result_rows,
        "by_kind": by_kind,
        "total_cents": total,
        "total_display": format_money(total),
        "tax_cents": int(tax_row["tax"]),
        "tax_display": format_money(int(tax_row["tax"])),
        "credit_note_tax_note": (
            "Credit notes carry no net/tax split; the full note amount "
            "reverses revenue in its issue month and tax is not adjusted."
        ),
    }


def overdue_invoices(conn: sqlite3.Connection, *, as_of: str | None = None) -> list[dict[str, Any]]:
    """Issued invoices past due with a balance, whether or not the
    sweep has marked them yet. Worst first."""
    day = _as_of(as_of)
    rows = conn.execute(
        "SELECT * FROM invoices WHERE status IN ('issued', 'overdue') "
        "AND due_at != '' AND due_at < ? AND total_cents > paid_cents "
        "ORDER BY due_at, id",
        (format_date(day),),
    ).fetchall()
    result = []
    for row in rows:
        entry = billing_invoices.invoice_dict(conn, row)
        entry["days_overdue"] = days_between(parse_date(str(row["due_at"]), field="due at"), day)
        result.append(entry)
    return result


def mark_overdue(
    conn: sqlite3.Connection, *, as_of: str | None = None, actor: str | None = None
) -> dict[str, Any]:
    """Sweep issued invoices past their due date into ``overdue``.

    This is the one report-side function that writes; it exists here
    because it is driven by the overdue view above, typically from a
    daily cron job.
    """
    day = _as_of(as_of)
    rows = conn.execute(
        "SELECT number FROM invoices WHERE status = 'issued' "
        "AND due_at != '' AND due_at < ? ORDER BY due_at, id",
        (format_date(day),),
    ).fetchall()
    numbers = [str(row["number"]) for row in rows]
    if numbers:
        with db.transaction(conn):
            conn.execute(
                "UPDATE invoices SET status = 'overdue' WHERE status = 'issued' "
                "AND due_at != '' AND due_at < ?",
                (format_date(day),),
            )
            _audit_invoice(
                conn, actor, "mark_overdue", "", {"as_of": format_date(day), "numbers": numbers}
            )
    return {"as_of": format_date(day), "marked": len(numbers), "numbers": numbers}
