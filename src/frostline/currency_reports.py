"""FX revaluation and currency exposure reports.

An issued invoice keeps the base-currency equivalent snapshotted at
issue. The revaluation report restates the *outstanding* balance of
every open non-base invoice at the FX rate covering ``as_of`` and
shows the unrealised gain or loss against the snapshot rate, so a
month-end close can see what currency movement did to receivables.
Payments are assumed to settle in the invoice currency, so the
outstanding balance converts as one amount. Invoices whose current
rate is missing are listed and counted but excluded from the
totals -- a missing rate is never papered over with a stale one.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.currency import _currency_row, convert_minor, resolve_fx
from frostline.currency_schema import require_currency_schema
from frostline.money import format_money
from frostline.timeutil import format_date, today_utc
from frostline.validation import require_date

OPEN_STATUSES = ("issued", "overdue")


def revaluation_report(conn: sqlite3.Connection, *, as_of: str | None = None) -> dict[str, Any]:
    """Restate open non-base receivables at the ``as_of`` FX rate."""
    require_currency_schema(conn)
    day = require_date(as_of, field="as of") if as_of is not None else today_utc()
    rows = conn.execute(
        "SELECT invoices.number, invoices.status, invoices.total_cents, "
        "invoices.paid_cents, invoices.due_at, customers.code AS customer_code, "
        "invoice_currencies.currency_code, invoice_currencies.base_currency_code, "
        "invoice_currencies.fx_rate_numerator, "
        "invoice_currencies.fx_rate_denominator, "
        "invoice_currencies.total_base_cents "
        "FROM invoices "
        "JOIN customers ON customers.id = invoices.customer_id "
        "JOIN invoice_currencies ON invoice_currencies.invoice_id = invoices.id "
        "WHERE invoices.status IN ('issued', 'overdue') "
        "AND invoice_currencies.snapshotted_at <> '' "
        "AND invoice_currencies.currency_code <> invoice_currencies.base_currency_code "
        "AND invoices.total_cents > invoices.paid_cents "
        "ORDER BY invoices.due_at, invoices.number"
    ).fetchall()
    entries: list[dict[str, Any]] = []
    total_outstanding_base_snapshot = 0
    total_outstanding_base_current = 0
    missing = 0
    for row in rows:
        outstanding = int(row["total_cents"]) - int(row["paid_cents"])
        currency_row = _currency_row(conn, str(row["currency_code"]))
        base_row = _currency_row(conn, str(row["base_currency_code"]))
        snapshot_base = convert_minor(
            outstanding,
            rate_numerator=int(row["fx_rate_numerator"]),
            rate_denominator=int(row["fx_rate_denominator"]),
            from_minor_units=int(currency_row["minor_units"]),
            to_minor_units=int(base_row["minor_units"]),
        )
        current_rate = resolve_fx(
            conn,
            from_code=str(row["currency_code"]),
            to_code=str(row["base_currency_code"]),
            on_date=day,
        )
        if current_rate is None:
            missing += 1
            current_base = None
            gain_loss = None
        else:
            current_base = convert_minor(
                outstanding,
                rate_numerator=current_rate[0],
                rate_denominator=current_rate[1],
                from_minor_units=int(currency_row["minor_units"]),
                to_minor_units=int(base_row["minor_units"]),
            )
            gain_loss = current_base - snapshot_base
            total_outstanding_base_snapshot += snapshot_base
            total_outstanding_base_current += current_base
        entries.append(
            {
                "invoice_number": row["number"],
                "customer_code": row["customer_code"],
                "status": row["status"],
                "due_at": row["due_at"],
                "currency_code": row["currency_code"],
                "base_currency_code": row["base_currency_code"],
                "outstanding_cents": outstanding,
                "outstanding_display": format_money(outstanding, str(row["currency_code"])),
                "snapshot_rate_numerator": int(row["fx_rate_numerator"]),
                "snapshot_rate_denominator": int(row["fx_rate_denominator"]),
                "outstanding_base_snapshot_cents": snapshot_base,
                "current_rate_numerator": current_rate[0] if current_rate else None,
                "current_rate_denominator": current_rate[1] if current_rate else None,
                "outstanding_base_current_cents": current_base,
                "gain_loss_base_cents": gain_loss,
                "fx_missing": current_rate is None,
            }
        )
    return {
        "as_of": format_date(day),
        "invoices": len(entries),
        "fx_missing": missing,
        "outstanding_base_snapshot_cents": total_outstanding_base_snapshot,
        "outstanding_base_current_cents": total_outstanding_base_current,
        "gain_loss_base_cents": (total_outstanding_base_current - total_outstanding_base_snapshot),
        "rows": entries,
    }


def exposure_report(conn: sqlite3.Connection) -> dict[str, Any]:
    """Open receivables grouped by invoice currency.

    Base equivalents use each invoice's issue-time snapshot rate;
    the revaluation report is the place for current-rate figures.
    """
    require_currency_schema(conn)
    rows = conn.execute(
        "SELECT invoice_currencies.currency_code, "
        "invoice_currencies.base_currency_code, COUNT(*) AS invoices, "
        "SUM(invoices.total_cents - invoices.paid_cents) AS outstanding_cents "
        "FROM invoices "
        "JOIN invoice_currencies ON invoice_currencies.invoice_id = invoices.id "
        "WHERE invoices.status IN ('issued', 'overdue') "
        "AND invoice_currencies.snapshotted_at <> '' "
        "AND invoices.total_cents > invoices.paid_cents "
        "GROUP BY invoice_currencies.currency_code, "
        "invoice_currencies.base_currency_code "
        "ORDER BY invoice_currencies.currency_code"
    ).fetchall()
    entries = [
        {
            "currency_code": row["currency_code"],
            "base_currency_code": row["base_currency_code"],
            "invoices": int(row["invoices"]),
            "outstanding_cents": int(row["outstanding_cents"]),
            "outstanding_display": format_money(
                int(row["outstanding_cents"]), str(row["currency_code"])
            ),
        }
        for row in rows
    ]
    return {"currencies": len(entries), "rows": entries}
