"""Inventory movement history and ledger verification.

Split from :mod:`frostline.inventory_queries` (which owns stock
availability, FEFO planning, and expiry risk) so each module stays
reviewable. Nothing here mutates stock: verification re-derives lot
balances from the movement ledger and reports any drift.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import ValidationError
from frostline.inventory_common import (
    MOVEMENT_KINDS,
    customer_row,
    location_row,
    lot_row,
    product_label,
)
from frostline.render import row_to_dict
from frostline.timeutil import add_days, normalize_ts, parse_date
from frostline.validation import (
    require_choice,
    require_code,
    require_pagination,
    where_clause,
)


def _movement_bound(value: str, *, field: str, end_of_day: bool) -> str:
    if "T" in value or " " in value:
        return normalize_ts(value, field=field)
    day = parse_date(value, field=field)
    if end_of_day:
        return add_days(day, 1).isoformat()
    return day.isoformat()


def list_movements(
    conn: sqlite3.Connection,
    *,
    lot_id: int | None = None,
    customer_code: str | None = None,
    sku: str | None = None,
    location_code: str | None = None,
    kind: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Movement ledger entries, newest first, with optional filters.

    ``date_from`` and ``date_to`` accept a date (whole days, inclusive)
    or a full timestamp. A location filter matches either leg of a
    movement, so a location's history shows stock arriving and leaving.
    """
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if lot_id is not None:
        lot_row(conn, lot_id)
        clauses.append("m.lot_id = ?")
        params.append(lot_id)
    if customer_code is not None:
        clauses.append("p.customer_id = ?")
        params.append(customer_row(conn, customer_code)["id"])
    if sku is not None:
        clauses.append("p.sku = ?")
        params.append(require_code(sku, field="sku"))
    if location_code is not None:
        location_id = location_row(conn, location_code)["id"]
        clauses.append("(m.from_location_id = ? OR m.to_location_id = ?)")
        params.extend([location_id, location_id])
    if kind is not None:
        clauses.append("m.kind = ?")
        params.append(require_choice(kind, MOVEMENT_KINDS, field="movement kind"))
    if date_from is not None:
        clauses.append("m.created_at >= ?")
        params.append(_movement_bound(date_from, field="date from", end_of_day=False))
    if date_to is not None:
        clauses.append("m.created_at < ?")
        params.append(_movement_bound(date_to, field="date to", end_of_day=True))
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ValidationError(f"date from {date_from} is after date to {date_to}")
    where = where_clause(clauses)
    rows = conn.execute(
        "SELECT m.*, l.lot_code, p.sku, c.code AS customer_code, "  # noqa: S608
        "fl.code AS from_location_code, tl.code AS to_location_code "
        "FROM movements m "
        "JOIN lots l ON l.id = m.lot_id "
        "JOIN products p ON p.id = l.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "LEFT JOIN locations fl ON fl.id = m.from_location_id "
        "LEFT JOIN locations tl ON tl.id = m.to_location_id "
        f"{where} ORDER BY m.id DESC LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def verify_lot(conn: sqlite3.Connection, *, lot_id: int) -> dict[str, Any]:
    """Recompute a lot's stock from the ledger and compare with positions.

    Expected quantity per location is the sum of signed movement deltas
    attributed to it (positive rows count at their destination, negative
    rows at their source). Any difference is drift: stock changed
    without a ledger row, or a ledger row without a stock change.
    """
    lot = lot_row(conn, lot_id)
    expected: dict[int, int] = {}
    for row in conn.execute(
        "SELECT qty_units, from_location_id, to_location_id FROM movements WHERE lot_id = ?",
        (lot_id,),
    ):
        qty = int(row["qty_units"])
        location_id = row["to_location_id"] if qty > 0 else row["from_location_id"]
        if location_id is None:
            continue
        expected[int(location_id)] = expected.get(int(location_id), 0) + qty
    actual: dict[int, int] = {
        int(row["location_id"]): int(row["qty_units"])
        for row in conn.execute(
            "SELECT location_id, qty_units FROM stock WHERE lot_id = ?", (lot_id,)
        )
    }
    locations: list[dict[str, Any]] = []
    for location_id in sorted(set(expected) | set(actual)):
        code_row = conn.execute(
            "SELECT code FROM locations WHERE id = ?", (location_id,)
        ).fetchone()
        expected_qty = expected.get(location_id, 0)
        actual_qty = actual.get(location_id, 0)
        locations.append(
            {
                "location_id": location_id,
                "location_code": code_row["code"] if code_row is not None else "",
                "expected_units": expected_qty,
                "actual_units": actual_qty,
                "drift_units": actual_qty - expected_qty,
            }
        )
    return {
        "lot_id": lot_id,
        "lot_code": lot["lot_code"],
        "product": product_label(conn, int(lot["product_id"])),
        "ok": all(entry["drift_units"] == 0 for entry in locations),
        "total_expected_units": sum(expected.values()),
        "total_actual_units": sum(actual.values()),
        "locations": locations,
    }


def verify_inventory(conn: sqlite3.Connection) -> dict[str, Any]:
    """Verify every lot against the ledger; report only the drifted ones."""
    lot_ids = [int(row["id"]) for row in conn.execute("SELECT id FROM lots ORDER BY id")]
    drifted = []
    for lot_id in lot_ids:
        result = verify_lot(conn, lot_id=lot_id)
        if not result["ok"]:
            drifted.append(result)
    return {
        "ok": not drifted,
        "lots_checked": len(lot_ids),
        "lots_with_drift": len(drifted),
        "drifted": drifted,
    }
