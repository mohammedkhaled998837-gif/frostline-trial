"""Expiry reporting: near-expiry warnings and reserved red flags.

Split from :mod:`frostline.counts_expiry` at the reporting seam;
the public name is re-exported there so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.counts_reports import _coerce_date
from frostline.render import row_to_dict
from frostline.timeutil import add_days, days_between, format_date
from frostline.validation import require_non_negative_int, require_text


def _lot_stock_totals(conn: sqlite3.Connection, lot_id: int) -> tuple[int, int]:
    row = conn.execute(
        "SELECT COALESCE(SUM(qty_units), 0) AS total, "
        "COALESCE(SUM(reserved_units), 0) AS reserved FROM stock WHERE lot_id = ?",
        (lot_id,),
    ).fetchone()
    return int(row["total"]), int(row["reserved"])


def near_expiry(
    conn: sqlite3.Connection,
    *,
    days: int = 30,
    as_of: str | date | None = None,
    customer_code: str | None = None,
) -> list[dict[str, Any]]:
    """Lots expiring within ``days`` that still hold stock, soonest first.

    Already-expired lots are excluded; they belong to the sweep, not
    to a warning report. Units at risk are the unreserved units that
    will be written off if nobody sells or moves them in time.
    """
    require_non_negative_int(days, field="days")
    reference = _coerce_date(as_of)
    horizon = format_date(add_days(reference, days))
    clauses = [
        "lots.expiry_date != ''",
        "lots.expiry_date >= ?",
        "lots.expiry_date <= ?",
        "lots.status IN ('available', 'quarantine')",
    ]
    params: list[object] = [format_date(reference), horizon]
    if customer_code is not None:
        clauses.append("customers.code = ?")
        params.append(require_text(customer_code, field="customer code").upper())
    rows = conn.execute(
        "SELECT lots.id AS lot_id, lots.lot_code AS lot_code, "  # noqa: S608
        "lots.expiry_date AS expiry_date, lots.status AS lot_status, "
        "products.sku AS sku, products.name AS product_name, "
        "customers.code AS customer_code, "
        "COALESCE(SUM(stock.qty_units), 0) AS units, "
        "COALESCE(SUM(stock.reserved_units), 0) AS reserved_units "
        "FROM lots "
        "JOIN products ON products.id = lots.product_id "
        "JOIN customers ON customers.id = products.customer_id "
        "LEFT JOIN stock ON stock.lot_id = lots.id "
        f"WHERE {' AND '.join(clauses)} "
        "GROUP BY lots.id HAVING units > 0 "
        "ORDER BY lots.expiry_date, customers.code, products.sku, lots.lot_code",
        params,
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        entry = row_to_dict(row)
        entry["lot"] = f"{row['customer_code']}:{row['sku']}:{row['lot_code']}"
        entry["days_to_expiry"] = days_between(reference, _coerce_date(str(row["expiry_date"])))
        entry["units_at_risk"] = int(row["units"]) - int(row["reserved_units"])
        result.append(entry)
    return result


def _reserved_red_flags(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT lots.id AS lot_id, lots.lot_code AS lot_code, "
        "lots.expiry_date AS expiry_date, products.sku AS sku, "
        "customers.code AS customer_code, locations.code AS location_code, "
        "stock.reserved_units AS reserved_units, "
        "(SELECT GROUP_CONCAT(allocations.id) FROM allocations "
        "WHERE allocations.lot_id = lots.id "
        "AND allocations.location_id = locations.id "
        "AND allocations.status = 'reserved') AS allocation_ids "
        "FROM stock "
        "JOIN lots ON lots.id = stock.lot_id "
        "JOIN products ON products.id = lots.product_id "
        "JOIN customers ON customers.id = products.customer_id "
        "JOIN locations ON locations.id = stock.location_id "
        "WHERE lots.status = 'expired' AND stock.reserved_units > 0 "
        "ORDER BY customers.code, products.sku, lots.lot_code, locations.code"
    ).fetchall()
    flags: list[dict[str, Any]] = []
    for row in rows:
        entry = row_to_dict(row)
        entry["lot"] = f"{row['customer_code']}:{row['sku']}:{row['lot_code']}"
        raw_ids = row["allocation_ids"]
        entry["allocation_ids"] = [int(part) for part in str(raw_ids).split(",")] if raw_ids else []
        flags.append(entry)
    return flags
