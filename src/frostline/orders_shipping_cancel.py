"""Cancellation of orders before packing, restoring stock exactly.

Split out of :mod:`frostline.orders_shipping` (which owns the forward
pack/ship/deliver flow); ``cancel_order`` is re-exported there so
callers see one shipping module. Movement sign conventions live in
:mod:`frostline.orders_common`: cancel-after-pick writes positive
``return`` rows back into the allocation locations.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.errors import CapacityError, StateError
from frostline.inventory_common import record_movement
from frostline.orders_common import _allocations, _order_dict, _order_row
from frostline.timeutil import now_ts
from frostline.validation import optional_text

_CANCELLABLE = ("draft", "confirmed", "picking")

_audit = audit.entity_recorder("order", "order")


def cancel_order(
    conn: sqlite3.Connection,
    reference: str,
    *,
    reason: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Cancel from draft/confirmed/picking, restoring stock exactly.

    Reserved units are released; picked units go back into their
    allocation locations with ``return`` movements and the lines'
    picked quantities reset, so on-hand matches the pre-order state.
    Packed or later orders cannot cancel: the pallet is built.
    """
    cancel_reason = optional_text(reason, field="reason")
    released_units = 0
    returned_units = 0
    # Status and capacity checks inside the transaction: a concurrent
    # pack/ship (or a refill of the return slot) must not commit
    # between the check and the cancel writes.
    with db.transaction(conn):
        order = _order_row(conn, reference)
        if order["status"] not in _CANCELLABLE:
            raise StateError(
                f"order {order['reference']} is {order['status']}; only draft, "
                "confirmed, or picking orders can be cancelled"
            )
        # Picked units return to their slots; if a slot was refilled while
        # the pallet was staged, the return would overfill it. Refuse and
        # leave the order picking so the operator can free space first,
        # rather than creating the over-capacity state doctor flags.
        returns = conn.execute(
            "SELECT loc.code, loc.capacity_units, "
            "COALESCE(SUM(s.qty_units), 0) AS stored, picked.qty AS returning_units "
            "FROM (SELECT a.location_id, SUM(a.qty_units) AS qty FROM allocations a "
            "JOIN order_lines ol ON ol.id = a.order_line_id "
            "WHERE ol.order_id = ? AND a.status = 'picked' GROUP BY a.location_id) picked "
            "JOIN locations loc ON loc.id = picked.location_id "
            "LEFT JOIN stock s ON s.location_id = loc.id "
            "GROUP BY loc.id",
            (int(order["id"]),),
        ).fetchall()
        for row in returns:
            capacity = int(row["capacity_units"])
            if capacity > 0 and int(row["stored"]) + int(row["returning_units"]) > capacity:
                raise CapacityError(
                    f"cancelling would return {row['returning_units']} units to "
                    f"{row['code']}, which already holds {row['stored']} of "
                    f"{capacity}; free space before cancelling"
                )
        for allocation in _allocations(conn, int(order["id"])):
            qty = int(allocation["qty_units"])
            if allocation["status"] == "reserved":
                conn.execute(
                    "UPDATE stock SET reserved_units = reserved_units - ?, "
                    "updated_at = ? WHERE lot_id = ? AND location_id = ?",
                    (qty, now_ts(), allocation["lot_id"], allocation["location_id"]),
                )
                released_units += qty
            elif allocation["status"] == "picked":
                conn.execute(
                    "INSERT INTO stock (lot_id, location_id, qty_units, "
                    "reserved_units, updated_at) VALUES (?, ?, ?, 0, ?) "
                    "ON CONFLICT(lot_id, location_id) DO UPDATE SET "
                    "qty_units = qty_units + excluded.qty_units, "
                    "updated_at = excluded.updated_at",
                    (allocation["lot_id"], allocation["location_id"], qty, now_ts()),
                )
                record_movement(
                    conn,
                    kind="return",
                    lot_id=int(allocation["lot_id"]),
                    qty_units=qty,
                    from_location_id=None,
                    to_location_id=int(allocation["location_id"]),
                    reference=str(order["reference"]),
                    actor=actor,
                    note="cancelled order: picked units returned",
                )
                returned_units += qty
            else:
                continue
            conn.execute(
                "UPDATE allocations SET status = 'released' WHERE id = ?",
                (allocation["id"],),
            )
        conn.execute("UPDATE order_lines SET qty_picked = 0 WHERE order_id = ?", (order["id"],))
        conn.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order["id"],))
        _audit(
            conn,
            actor,
            "cancel",
            order["reference"],
            {
                "reason": cancel_reason,
                "released_units": released_units,
                "returned_units": returned_units,
            },
        )
    result = _order_dict(conn, _order_row(conn, reference))
    result["released_units"] = released_units
    result["returned_units"] = returned_units
    return result
