"""Picking reserved order allocations.

Split from :mod:`frostline.orders` (creation and FEFO confirmation) at
the point where reserved stock starts physically moving. Picking and
short-picking allocations live in :mod:`frostline.orders_picking`;
packing, shipping, delivery, and cancellation live in
:mod:`frostline.orders_shipping`. Both are re-exported here so callers
have one import point for fulfilment. Movement sign conventions are
documented in :mod:`frostline.orders_common`.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.errors import NotFoundError, StateError
from frostline.inventory_common import record_movement
from frostline.orders_common import (
    _order_dict,
    _order_row,
    _require_status,
)
from frostline.orders_shipping import (
    cancel_order,
    deliver_order,
    pack_order,
    ship_order,
)
from frostline.render import row_to_dict
from frostline.timeutil import now_ts, today_utc

__all__ = [
    "cancel_order",
    "deliver_order",
    "pack_order",
    "pick_allocation",
    "pick_list",
    "report_short_pick",
    "ship_order",
    "start_picking",
]

_audit = audit.entity_recorder("order", "order")


def start_picking(
    conn: sqlite3.Connection, reference: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Move a confirmed order into picking (first pick does this too)."""
    with db.transaction(conn):
        order = _order_row(conn, reference)
        _require_status(order, ("confirmed",), "start picking")
        conn.execute("UPDATE orders SET status = 'picking' WHERE id = ?", (order["id"],))
        _audit(conn, actor, "start_picking", order["reference"])
    return _order_dict(conn, _order_row(conn, reference))


def pick_list(conn: sqlite3.Connection, reference: str) -> list[dict[str, Any]]:
    """Reserved allocations in warehouse-walk order.

    Sorted by chamber, aisle, rack, level, then position so a picker
    walks each aisle once instead of zig-zagging by expiry date.
    """
    order = _order_row(conn, reference)
    _require_status(order, ("confirmed", "picking"), "show a pick list for")
    rows = conn.execute(
        "SELECT a.id AS allocation_id, a.qty_units, p.sku, p.name AS product_name, "
        "p.unit, l.lot_code, l.expiry_date, loc.code AS location_code, "
        "loc.aisle, loc.rack, loc.level, loc.position, ch.code AS chamber_code "
        "FROM allocations a "
        "JOIN order_lines ol ON ol.id = a.order_line_id "
        "JOIN products p ON p.id = ol.product_id "
        "JOIN lots l ON l.id = a.lot_id "
        "JOIN locations loc ON loc.id = a.location_id "
        "JOIN chambers ch ON ch.id = loc.chamber_id "
        "WHERE ol.order_id = ? AND a.status = 'reserved' "
        "ORDER BY ch.code, loc.aisle, loc.rack, loc.level, loc.position, a.id",
        (order["id"],),
    )
    return [row_to_dict(row) for row in rows]


def _allocation_row(
    conn: sqlite3.Connection, order: sqlite3.Row, allocation_id: int
) -> sqlite3.Row:
    row: sqlite3.Row | None = conn.execute(
        "SELECT a.*, ol.order_id FROM allocations a "
        "JOIN order_lines ol ON ol.id = a.order_line_id "
        "WHERE a.id = ? AND ol.order_id = ?",
        (allocation_id, order["id"]),
    ).fetchone()
    if row is None:
        raise NotFoundError("allocation", allocation_id)
    return row


def _apply_pick(
    conn: sqlite3.Connection,
    order: sqlite3.Row,
    allocation: sqlite3.Row,
    qty: int,
    *,
    actor: str | None,
    note: str,
) -> None:
    """Decrement stock, split the allocation, and log the pick."""
    conn.execute(
        "UPDATE stock SET qty_units = qty_units - ?, "
        "reserved_units = reserved_units - ?, updated_at = ? "
        "WHERE lot_id = ? AND location_id = ?",
        (qty, qty, now_ts(), allocation["lot_id"], allocation["location_id"]),
    )
    if qty == int(allocation["qty_units"]):
        conn.execute("UPDATE allocations SET status = 'picked' WHERE id = ?", (allocation["id"],))
    else:
        conn.execute(
            "UPDATE allocations SET qty_units = qty_units - ? WHERE id = ?",
            (qty, allocation["id"]),
        )
        conn.execute(
            "INSERT INTO allocations (order_line_id, lot_id, location_id, qty_units, "
            "status, created_at) VALUES (?, ?, ?, ?, 'picked', ?)",
            (
                allocation["order_line_id"],
                allocation["lot_id"],
                allocation["location_id"],
                qty,
                now_ts(),
            ),
        )
    conn.execute(
        "UPDATE order_lines SET qty_picked = qty_picked + ? WHERE id = ?",
        (qty, allocation["order_line_id"]),
    )
    record_movement(
        conn,
        kind="pick",
        lot_id=int(allocation["lot_id"]),
        qty_units=-qty,
        from_location_id=int(allocation["location_id"]),
        to_location_id=None,
        reference=str(order["reference"]),
        actor=actor,
        note=note,
    )


def _require_pickable_lot(conn: sqlite3.Connection, allocation: sqlite3.Row) -> None:
    """Re-check lot integrity at pick time, not only at confirm time.

    A lot can expire (or be condemned) between confirmation and the
    pick; the expiry sweep flags reserved units as a red flag exactly
    so a human intervenes, and picking them anyway would ship expired
    food under a clean-looking order.
    """
    lot = conn.execute(
        "SELECT lot_code, status, expiry_date FROM lots WHERE id = ?",
        (int(allocation["lot_id"]),),
    ).fetchone()
    if lot is None:
        raise NotFoundError("lot", int(allocation["lot_id"]))
    if lot["status"] != "available":
        raise StateError(
            f"lot {lot['lot_code']} is {lot['status']}; its reserved units "
            "cannot be picked until the lot is released"
        )
    if lot["expiry_date"] and str(lot["expiry_date"]) < today_utc().isoformat():
        raise StateError(
            f"lot {lot['lot_code']} expired on {lot['expiry_date']}; "
            "its reserved units cannot be picked"
        )


def _ensure_picking(conn: sqlite3.Connection, order: sqlite3.Row) -> None:
    _require_status(order, ("confirmed", "picking"), "pick")
    if order["status"] == "confirmed":
        conn.execute("UPDATE orders SET status = 'picking' WHERE id = ?", (order["id"],))


# Picking and short-picking live in orders_picking (split for size),
# which imports the allocation helpers from this module; the
# re-export therefore has to come after those definitions.
from frostline.orders_picking import pick_allocation, report_short_pick  # noqa: E402
