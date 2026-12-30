"""Picking and short-picking reserved order allocations.

Split out of :mod:`frostline.orders_fulfilment` (which owns starting
picking, the pick list, and the allocation helpers these functions
build on); the public names are re-exported there so callers see one
fulfilment module.

A location or chamber under an active access hold is not picked
from: both fences are consulted inside the pick transaction,
before any stock delta, so a hold placed after confirmation still
stops the pick.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.chamberhold import refuse_if_access_held
from frostline.errors import StateError, ValidationError
from frostline.inventory_common import record_movement
from frostline.locationhold import refuse_if_location_held
from frostline.orders_common import _order_dict, _order_row
from frostline.orders_fulfilment import (
    _allocation_row,
    _apply_pick,
    _audit,
    _ensure_picking,
    _require_pickable_lot,
)
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_non_negative_int, require_positive_int


def _refuse_if_pick_fenced(conn: sqlite3.Connection, allocation: sqlite3.Row) -> None:
    """Refuse picking from a held location or chamber.

    The allocation names its location by id; the fences key by
    code, so resolve the location and chamber codes first. A
    missing location row is corruption the pick cannot proceed
    past either way.
    """
    row = conn.execute(
        "SELECT l.code AS location_code, ch.code AS chamber_code "
        "FROM locations l JOIN chambers ch ON ch.id = l.chamber_id "
        "WHERE l.id = ?",
        (allocation["location_id"],),
    ).fetchone()
    if row is None:
        raise StateError(f"allocation location {allocation['location_id']} is missing")
    refuse_if_location_held(conn, str(row["location_code"]))
    refuse_if_access_held(conn, str(row["chamber_code"]))


def pick_allocation(
    conn: sqlite3.Connection,
    reference: str,
    *,
    allocation_id: int,
    qty: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Pick all or part of one reserved allocation.

    A partial pick splits the allocation: the picked part becomes a
    ``picked`` row and the remainder stays ``reserved`` for a later
    pick (or a short-pick report).
    """
    # Every state check runs inside the transaction: checking first
    # and writing later would let a concurrent pick/cancel commit in
    # between and this pick would then apply twice (or resurrect a
    # cancelled order) from the stale snapshot.
    with db.transaction(conn):
        order = _order_row(conn, reference)
        allocation = _allocation_row(conn, order, allocation_id)
        if allocation["status"] != "reserved":
            raise StateError(
                f"allocation {allocation_id} is {allocation['status']}; only reserved "
                "allocations can be picked"
            )
        amount = (
            int(allocation["qty_units"])
            if qty is None
            else require_positive_int(qty, field="pick quantity")
        )
        if amount > int(allocation["qty_units"]):
            raise ValidationError(
                f"cannot pick {amount} from allocation {allocation_id}: "
                f"only {allocation['qty_units']} reserved"
            )
        _require_pickable_lot(conn, allocation)
        _refuse_if_pick_fenced(conn, allocation)
        _ensure_picking(conn, order)
        _apply_pick(conn, order, allocation, amount, actor=actor, note="")
        _audit(
            conn,
            actor,
            "pick",
            order["reference"],
            {"allocation_id": allocation_id, "qty": amount},
        )
    return _order_dict(conn, _order_row(conn, reference))


def report_short_pick(
    conn: sqlite3.Connection,
    reference: str,
    *,
    allocation_id: int,
    picked_qty: int,
    reason: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Record that a slot held less than reserved (damage, miscount).

    ``picked_qty`` good units are picked; the remainder is written off
    the location (on-hand and reserved both drop, with an ``adjust``
    movement) so the stock record stops promising units that are not
    there, and the line shows the difference as short. The reason is
    kept on the movement and audit entries.
    """
    picked = require_non_negative_int(picked_qty, field="picked quantity")
    note = optional_text(reason, field="reason")
    if not note:
        raise ValidationError("a short pick needs a reason (damage, missing, ...)")
    with db.transaction(conn):
        order = _order_row(conn, reference)
        allocation = _allocation_row(conn, order, allocation_id)
        if allocation["status"] != "reserved":
            raise StateError(
                f"allocation {allocation_id} is {allocation['status']}; only reserved "
                "allocations can be short-picked"
            )
        reserved = int(allocation["qty_units"])
        if picked >= reserved:
            raise ValidationError(
                f"short pick of {picked} against {reserved} reserved is not short; "
                "use a normal pick"
            )
        if picked:
            _require_pickable_lot(conn, allocation)
        _refuse_if_pick_fenced(conn, allocation)
        released = reserved - picked
        _ensure_picking(conn, order)
        if picked:
            _apply_pick(conn, order, allocation, picked, actor=actor, note=note)
            # _apply_pick shrank the reserved row; release what remains.
            conn.execute(
                "UPDATE allocations SET status = 'released' WHERE id = ?",
                (allocation["id"],),
            )
        else:
            conn.execute(
                "UPDATE allocations SET status = 'released' WHERE id = ?",
                (allocation["id"],),
            )
        conn.execute(
            "UPDATE stock SET qty_units = qty_units - ?, "
            "reserved_units = reserved_units - ?, updated_at = ? "
            "WHERE lot_id = ? AND location_id = ?",
            (released, released, now_ts(), allocation["lot_id"], allocation["location_id"]),
        )
        record_movement(
            conn,
            kind="adjust",
            lot_id=int(allocation["lot_id"]),
            qty_units=-released,
            from_location_id=int(allocation["location_id"]),
            to_location_id=None,
            reference=str(order["reference"]),
            actor=actor,
            note=f"short pick released: {note}",
        )
        _audit(
            conn,
            actor,
            "short_pick",
            order["reference"],
            {
                "allocation_id": allocation_id,
                "picked": picked,
                "released": released,
                "reason": note,
            },
        )
    return _order_dict(conn, _order_row(conn, reference))
