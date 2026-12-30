"""FEFO planning and expiry risk for stored lots.

Split from :mod:`frostline.inventory_queries` (which owns stock
availability) so each module stays reviewable. Nothing here mutates
stock: ``plan_fefo`` is a pure planner that says which lots and
locations an order should draw from, and the caller decides whether
to reserve them.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.errors import InsufficientStockError
from frostline.inventory_common import customer_row, product_label, product_row
from frostline.timeutil import add_days, days_between, parse_date, today_utc
from frostline.validation import require_non_negative_int, require_positive_int


def plan_fefo(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    sku: str,
    qty: int,
    today: date | None = None,
    allow_partial: bool = False,
) -> dict[str, Any]:
    """Plan a first-expired-first-out draw of ``qty`` units. Pure: no writes.

    Candidate stock is unreserved units in available lots that have not
    passed their expiry date (the expiry date itself is the last usable
    day), sitting in active locations of active chambers. Lines are
    ordered by expiry date, then received date, then lot id, then
    location code; undated lots are drawn last because they cannot
    expire. Raises :class:`InsufficientStockError` when the warehouse
    cannot cover the request, unless ``allow_partial`` returns the
    shortfall in the plan instead.
    """
    require_positive_int(qty, field="quantity")
    product = product_row(conn, customer_code, sku)
    reference_day = today or today_utc()
    rows = conn.execute(
        "SELECT s.lot_id, l.lot_code, l.expiry_date, l.received_at, "
        "s.location_id, loc.code AS location_code, "
        "(s.qty_units - s.reserved_units) AS available_units "
        "FROM stock s "
        "JOIN lots l ON l.id = s.lot_id "
        "JOIN locations loc ON loc.id = s.location_id "
        "JOIN chambers ch ON ch.id = loc.chamber_id "
        "WHERE l.product_id = ? AND l.status = 'available' "
        "AND (l.expiry_date = '' OR l.expiry_date >= ?) "
        "AND loc.status = 'active' AND ch.status = 'active' "
        "AND loc.kind NOT IN ('quarantine', 'dock') "
        "AND s.qty_units > s.reserved_units "
        "ORDER BY (l.expiry_date = ''), l.expiry_date, "
        "(l.received_at = ''), l.received_at, l.id, loc.code",
        (product["id"], reference_day.isoformat()),
    ).fetchall()
    total_available = sum(int(row["available_units"]) for row in rows)
    if total_available < qty and not allow_partial:
        raise InsufficientStockError(product_label(conn, int(product["id"])), qty, total_available)
    lines: list[dict[str, Any]] = []
    remaining = qty
    for row in rows:
        if remaining <= 0:
            break
        take = min(remaining, int(row["available_units"]))
        lines.append(
            {
                "lot_id": int(row["lot_id"]),
                "lot_code": row["lot_code"],
                "expiry_date": row["expiry_date"],
                "received_at": row["received_at"],
                "location_id": int(row["location_id"]),
                "location_code": row["location_code"],
                "qty_units": take,
            }
        )
        remaining -= take
    return {
        "customer_code": customer_row(conn, customer_code)["code"],
        "sku": product["sku"],
        "requested_units": qty,
        "allocated_units": qty - remaining,
        "shortfall_units": remaining,
        "available_units": total_available,
        "lines": lines,
    }


def expiry_report(
    conn: sqlite3.Connection,
    *,
    within_days: int = 30,
    today: date | None = None,
    customer_code: str | None = None,
) -> dict[str, Any]:
    """Lots expiring soon and lots already expired, with units at risk.

    Only lots still holding stock are reported: an expired lot with no
    units left is history, not a food-safety problem.
    """
    require_non_negative_int(within_days, field="within days")
    reference_day = today or today_utc()
    horizon = add_days(reference_day, within_days)
    clauses = ["l.expiry_date != ''", "l.status != 'depleted'"]
    params: list[object] = []
    if customer_code is not None:
        clauses.append("p.customer_id = ?")
        params.append(customer_row(conn, customer_code)["id"])
    rows = conn.execute(
        "SELECT l.*, p.sku, c.code AS customer_code, "  # noqa: S608
        "COALESCE(SUM(s.qty_units), 0) AS on_hand, "
        "COALESCE(SUM(s.reserved_units), 0) AS reserved "
        "FROM lots l JOIN products p ON p.id = l.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "LEFT JOIN stock s ON s.lot_id = l.id "
        f"WHERE {' AND '.join(clauses)} "
        "GROUP BY l.id HAVING on_hand > 0 ORDER BY l.expiry_date, l.id",
        params,
    ).fetchall()
    expiring: list[dict[str, Any]] = []
    expired: list[dict[str, Any]] = []
    for row in rows:
        expiry = parse_date(str(row["expiry_date"]), field="expiry date")
        entry = {
            "lot_id": int(row["id"]),
            "lot_code": row["lot_code"],
            "customer_code": row["customer_code"],
            "sku": row["sku"],
            "status": row["status"],
            "expiry_date": row["expiry_date"],
            "days_to_expiry": days_between(reference_day, expiry),
            "on_hand_units": int(row["on_hand"]),
            "reserved_units": int(row["reserved"]),
        }
        if expiry < reference_day:
            expired.append(entry)
        elif expiry <= horizon:
            expiring.append(entry)
    return {
        "today": reference_day.isoformat(),
        "within_days": within_days,
        "expiring": expiring,
        "expired": expired,
        "expiring_units": sum(int(entry["on_hand_units"]) for entry in expiring),
        "expired_units": sum(int(entry["on_hand_units"]) for entry in expired),
    }


__all__ = [
    "expiry_report",
    "plan_fefo",
]
