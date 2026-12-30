"""Stock-row primitives for cycle counts and related work.

Split from :mod:`frostline.counts_common` for size and re-exported
there, so existing imports keep working: fetching one stock row,
judging a location's occupancy and capacity, and applying a signed
delta to a stock row under the movement-sign convention described
in :mod:`frostline.counts_common`.
"""

from __future__ import annotations

import sqlite3

from frostline.db import fetch_one
from frostline.errors import CapacityError, InsufficientStockError
from frostline.timeutil import now_ts


def stock_row(conn: sqlite3.Connection, *, lot_id: int, location_id: int) -> sqlite3.Row | None:
    return fetch_one(
        conn,
        "SELECT * FROM stock WHERE lot_id = ? AND location_id = ?",
        (lot_id, location_id),
    )


def location_occupancy(conn: sqlite3.Connection, location_id: int) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(qty_units), 0) AS total FROM stock WHERE location_id = ?",
        (location_id,),
    ).fetchone()
    return int(row["total"])


def check_capacity(conn: sqlite3.Connection, location: sqlite3.Row, adding: int) -> None:
    """Reject a putaway that would overflow a capacitated location.

    A capacity of zero means the location is uncapacitated (bulk floor
    space, a dock), matching the locations module convention.
    """
    capacity = int(location["capacity_units"])
    if capacity <= 0:
        return
    occupancy = location_occupancy(conn, int(location["id"]))
    if occupancy + adding > capacity:
        raise CapacityError(
            f"location {location['code']} holds {occupancy} of {capacity} units; "
            f"adding {adding} would overflow it"
        )


def adjust_stock_qty(conn: sqlite3.Connection, *, lot_id: int, location_id: int, delta: int) -> int:
    """Apply a signed delta to one stock row, creating it if needed.

    Returns the new quantity. Callers validate bounds (never below the
    reserved quantity, never negative) before calling; the relative,
    guarded update re-judges them atomically so a concurrent writer
    cannot turn the delta into a lost update or a CHECK violation.
    """
    existing = stock_row(conn, lot_id=lot_id, location_id=location_id)
    if existing is None:
        if delta < 0:
            raise InsufficientStockError(f"lot {lot_id}", -delta, 0)
        conn.execute(
            "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, updated_at) "
            "VALUES (?, ?, ?, 0, ?)",
            (lot_id, location_id, delta, now_ts()),
        )
        return delta
    cursor = conn.execute(
        "UPDATE stock SET qty_units = qty_units + ?, updated_at = ? "
        "WHERE id = ? AND qty_units + ? >= reserved_units",
        (delta, now_ts(), int(existing["id"]), delta),
    )
    if cursor.rowcount != 1:
        fresh = stock_row(conn, lot_id=lot_id, location_id=location_id)
        available = (
            int(fresh["qty_units"]) - int(fresh["reserved_units"]) if fresh is not None else 0
        )
        raise InsufficientStockError(f"lot {lot_id}", -delta, max(0, available))
    fresh = stock_row(conn, lot_id=lot_id, location_id=location_id)
    return int(fresh["qty_units"]) if fresh is not None else 0
