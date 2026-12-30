"""Read-only damage and quarantine reports.

Split from :mod:`frostline.counts_damage` at the reporting seam;
the public names are re-exported there so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.counts_reports import _coerce_date
from frostline.render import row_to_dict
from frostline.timeutil import format_date
from frostline.validation import where_clause


def damage_summary(
    conn: sqlite3.Connection,
    *,
    since: str | date | None = None,
    until: str | date | None = None,
) -> dict[str, Any]:
    """Damage totals by disposition, reason, and customer for a period."""
    clauses: list[str] = []
    params: list[object] = []
    if since is not None:
        clauses.append("substr(damage_events.reported_at, 1, 10) >= ?")
        params.append(format_date(_coerce_date(since)))
    if until is not None:
        clauses.append("substr(damage_events.reported_at, 1, 10) <= ?")
        params.append(format_date(_coerce_date(until)))
    where = where_clause(clauses)

    def grouped(group_sql: str, label: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            f"SELECT {group_sql} AS {label}, COUNT(*) AS events, "  # noqa: S608
            "COALESCE(SUM(damage_events.qty_units), 0) AS units, "
            "SUM(CASE WHEN damage_events.status = 'open' THEN 1 ELSE 0 END) AS open_events "
            f"FROM damage_events "
            "JOIN lots ON lots.id = damage_events.lot_id "
            "JOIN products ON products.id = lots.product_id "
            "JOIN customers ON customers.id = products.customer_id "
            f"{where} GROUP BY {label} ORDER BY units DESC, {label}",
            params,
        ).fetchall()
        return [row_to_dict(row) for row in rows]

    totals = conn.execute(
        "SELECT COUNT(*) AS events, "  # noqa: S608
        "COALESCE(SUM(damage_events.qty_units), 0) AS units, "
        "SUM(CASE WHEN damage_events.status = 'open' THEN 1 ELSE 0 END) AS open_events "
        f"FROM damage_events {where}",
        params,
    ).fetchone()
    return {
        "since": format_date(_coerce_date(since)) if since is not None else "",
        "until": format_date(_coerce_date(until)) if until is not None else "",
        "events": int(totals["events"]),
        "units": int(totals["units"]),
        "open_events": int(totals["open_events"] or 0),
        "by_disposition": grouped("damage_events.disposition", "disposition"),
        "by_reason": grouped("damage_events.reason", "reason"),
        "by_customer": grouped("customers.code", "customer_code"),
    }


def quarantined_stock(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Everything currently sitting in quarantine locations."""
    rows = conn.execute(
        "SELECT locations.code AS location_code, chambers.code AS chamber_code, "
        "customers.code AS customer_code, products.sku AS sku, "
        "lots.id AS lot_id, lots.lot_code AS lot_code, lots.status AS lot_status, "
        "lots.expiry_date AS expiry_date, stock.qty_units AS qty_units, "
        "stock.reserved_units AS reserved_units "
        "FROM stock "
        "JOIN locations ON locations.id = stock.location_id "
        "JOIN chambers ON chambers.id = locations.chamber_id "
        "JOIN lots ON lots.id = stock.lot_id "
        "JOIN products ON products.id = lots.product_id "
        "JOIN customers ON customers.id = products.customer_id "
        "WHERE locations.kind = 'quarantine' AND stock.qty_units > 0 "
        "ORDER BY locations.code, customers.code, products.sku, lots.lot_code"
    ).fetchall()
    result = []
    for row in rows:
        entry = row_to_dict(row)
        entry["lot"] = f"{row['customer_code']}:{row['sku']}:{row['lot_code']}"
        result.append(entry)
    return result
