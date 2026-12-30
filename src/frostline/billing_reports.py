"""Billing reports: balances, aging, revenue, and overdue handling.

Except for the overdue sweep, these reports never change state.
Balances count issued and overdue
invoices as owed (drafts are shown separately, voids and paid
invoices not at all). Aging buckets open balances by days past the
due date. Revenue is recognized on issue, before tax, with tax
reported alongside; see ``billing_invoices`` for the lifecycle.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from typing import Any

from frostline import audit, billing, billing_invoices, db
from frostline.errors import ValidationError
from frostline.money import format_money
from frostline.timeutil import days_between, format_date, parse_date, today_utc
from frostline.validation import AGING_BUCKETS, aging_bucket

_audit_invoice = audit.entity_recorder("invoice", "invoice")


def _as_of(as_of: str | None) -> date:
    return parse_date(as_of, field="as of") if as_of else today_utc()


def customer_balance(conn: sqlite3.Connection, customer_code: str) -> dict[str, Any]:
    """What a customer owes right now, against their credit limit."""
    customer = billing.get_customer(conn, customer_code)
    row = conn.execute(
        "SELECT "
        "COALESCE(SUM(CASE WHEN status IN ('issued', 'overdue') "
        "THEN total_cents - paid_cents ELSE 0 END), 0) AS open_balance, "
        "COALESCE(SUM(CASE WHEN status = 'overdue' "
        "THEN total_cents - paid_cents ELSE 0 END), 0) AS overdue_balance, "
        "COALESCE(SUM(CASE WHEN status = 'draft' THEN total_cents ELSE 0 END), 0) "
        "AS draft_total, "
        "COALESCE(SUM(CASE WHEN status IN ('issued', 'overdue') THEN 1 ELSE 0 END), 0) "
        "AS open_invoices "
        "FROM invoices WHERE customer_id = ?",
        (int(customer["id"]),),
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
    """Issued revenue by month and charge kind, before tax."""
    clauses = ["invoices.status IN ('issued', 'paid', 'overdue')", "invoices.issued_at != ''"]
    params: list[object] = []
    if from_month is not None:
        clauses.append("substr(invoices.issued_at, 1, 7) >= ?")
        params.append(_validate_month(from_month, field="from month"))
    if to_month is not None:
        clauses.append("substr(invoices.issued_at, 1, 7) <= ?")
        params.append(_validate_month(to_month, field="to month"))
    if from_month is not None and to_month is not None and from_month > to_month:
        raise ValidationError(f"from month {from_month} is after to month {to_month}")
    where = " AND ".join(clauses)
    rows = conn.execute(
        "SELECT substr(invoices.issued_at, 1, 7) AS month, invoice_lines.kind, "  # noqa: S608
        "SUM(invoice_lines.amount_cents) AS amount_cents, "
        "SUM(invoice_lines.qty_units) AS qty_units "
        "FROM invoice_lines JOIN invoices ON invoices.id = invoice_lines.invoice_id "
        f"WHERE {where} GROUP BY month, invoice_lines.kind ORDER BY month, kind",
        params,
    ).fetchall()
    tax_row = conn.execute(
        f"SELECT COALESCE(SUM(tax_cents), 0) AS tax FROM invoices WHERE {where}",  # noqa: S608
        params,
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
