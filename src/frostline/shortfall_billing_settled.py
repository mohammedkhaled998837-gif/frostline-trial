"""Settled contract-month derivation for shortfall billing.

The read-only half of :mod:`frostline.shortfall_billing`: which
contract months have settled (covered window fully elapsed), what
fee each derives through the shortfall report, and the invoice
line a settled month prices as. Split from the core module; the
names are re-exported there so callers keep one import.
"""

from __future__ import annotations

import calendar
import sqlite3
from datetime import date
from typing import Any

from frostline.timeutil import format_date, parse_date

# Unbilled scans walk contract months backwards from the as-of
# date; twenty years of months is far beyond any real contract and
# keeps a hostile valid_to from turning the report into a hang.
_MAX_SCAN_MONTHS = 240


def _month_label(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + delta
    return total // 12, total % 12 + 1


def _contract_months(valid_from: date, valid_to: date, *, through: date) -> list[tuple[str, date]]:
    """(month, covered window end) pairs settled by ``through``.

    A month settles when its covered window -- the contract window
    clipped to the calendar month -- has fully elapsed, i.e. the
    window end is before ``through``. Months are returned oldest
    first, bounded to the most recent ``_MAX_SCAN_MONTHS``.
    """
    floor_year, floor_month = _shift_month(through.year, through.month, -_MAX_SCAN_MONTHS)
    cursor_year, cursor_month = max((valid_from.year, valid_from.month), (floor_year, floor_month))
    months: list[tuple[str, date]] = []
    while (cursor_year, cursor_month) <= (valid_to.year, valid_to.month):
        month_end = date(
            cursor_year, cursor_month, calendar.monthrange(cursor_year, cursor_month)[1]
        )
        window_end = min(month_end, valid_to)
        if window_end < through:
            months.append((_month_label(cursor_year, cursor_month), window_end))
        cursor_year, cursor_month = _shift_month(cursor_year, cursor_month, 1)
    return months


def _fee_report(conn: sqlite3.Connection, contract_number: str, month: str) -> dict[str, Any]:
    """The shortfall report for one contract-month (single arithmetic).

    Imported lazily: ``contracts_reports`` prices through
    ``billing``, and ``billing`` prices shortfall lines through
    this module, so a top-level import would be circular.
    """
    from frostline import contracts_reports  # noqa: PLC0415

    return contracts_reports.shortfall_report(conn, contract_number, month=month)


def _active_links(conn: sqlite3.Connection) -> set[tuple[int, str]]:
    """(contract_id, month) pairs already charged on a live invoice."""
    rows = conn.execute(
        "SELECT links.contract_id, links.month FROM contract_shortfall_billing links "
        "JOIN invoices ON invoices.id = links.invoice_id "
        "WHERE links.released_at = '' AND invoices.status != 'void'"
    ).fetchall()
    return {(int(row["contract_id"]), str(row["month"])) for row in rows}


def _settled_charges(
    conn: sqlite3.Connection,
    *,
    customer_id: int | None,
    period_start: date | None,
    period_end: date | None,
    through: date,
) -> list[dict[str, Any]]:
    """Settled, uncharged contract-months with their derived fees.

    Every entry carries ``fee_cents`` as an int, or ``None`` when
    the month has a shortfall no rate can price. Zero-fee months
    are included so previews can count them; callers filter.
    """
    clauses = ["contracts.status IN ('active', 'expired')"]
    params: list[object] = []
    if customer_id is not None:
        clauses.append("contracts.customer_id = ?")
        params.append(customer_id)
    rows = conn.execute(
        "SELECT contracts.id, contracts.number, contracts.customer_id, "  # noqa: S608
        "contracts.valid_from, contracts.valid_to, customers.code AS customer_code "
        "FROM customer_contracts contracts "
        "JOIN customers ON customers.id = contracts.customer_id "
        f"WHERE {' AND '.join(clauses)} "  # fixed clauses, bound params
        "ORDER BY contracts.valid_from, contracts.id",
        params,
    ).fetchall()
    charged = _active_links(conn)
    settled: list[dict[str, Any]] = []
    for row in rows:
        valid_from = parse_date(str(row["valid_from"]), field="valid from")
        valid_to = parse_date(str(row["valid_to"]), field="valid to")
        for month, window_end in _contract_months(valid_from, valid_to, through=through):
            if period_start is not None and window_end < period_start:
                continue
            if period_end is not None and window_end > period_end:
                continue
            if (int(row["id"]), month) in charged:
                continue
            report = _fee_report(conn, str(row["number"]), month)
            settled.append(
                {
                    "contract_id": int(row["id"]),
                    "contract_number": str(row["number"]),
                    "customer_id": int(row["customer_id"]),
                    "customer_code": str(row["customer_code"]),
                    "month": month,
                    "window_start": str(report["window_start"]),
                    "window_end": format_date(window_end),
                    "committed_unit_days": int(report["committed_unit_days"]),
                    "actual_unit_days": int(report["actual_unit_days"]),
                    "shortfall_unit_days": int(report["shortfall_unit_days"]),
                    "storage_rate_cents": report["storage_rate_cents_per_unit_day"],
                    "fee_bps": int(report["shortfall_fee_bps"]),
                    "fee_cents": report["shortfall_fee_cents"],
                }
            )
    settled.sort(key=lambda entry: (entry["window_end"], entry["contract_id"]))
    return settled


def _charge_line(entry: dict[str, Any]) -> dict[str, Any]:
    """One invoice line per contract-month, priced whole like tempering."""
    return {
        "kind": "shortfall",
        "description": (
            f"Commitment shortfall {entry['contract_number']} {entry['month']} "
            f"({entry['shortfall_unit_days']} unit-days short of "
            f"{entry['committed_unit_days']} committed, "
            f"{entry['fee_bps']} bps of storage value)"
        ),
        "qty_units": 1,
        "unit_cents": int(entry["fee_cents"]),
        "amount_cents": int(entry["fee_cents"]),
    }
