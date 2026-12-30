"""Stock corrections and removals, with their ledger writes.

Split out of :mod:`frostline.inventory_stock`, which re-exports
these operations so callers keep one entry point. Every quantity
change writes a signed row to the ``movements`` ledger in the same
transaction as the stock update, following the sign convention
documented in :mod:`frostline.inventory`.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import InsufficientStockError, StateError, ValidationError
from frostline.inventory_common import (
    ADJUST_KINDS,
    REMOVE_KINDS,
    apply_stock_delta,
    ensure_capacity,
    ensure_location_writable,
    ensure_temperature_compatible,
    location_row,
    lot_row,
    record_lot_audit,
    record_movement,
    stock_dict,
)
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_non_negative_int,
    require_positive_int,
    require_text,
)

__all__ = ["adjust_stock", "remove_stock"]


def adjust_stock(
    conn: sqlite3.Connection,
    *,
    lot_id: int,
    location_code: str,
    new_qty: int | None = None,
    delta: int | None = None,
    reason: str,
    kind: str = "adjust",
    actor: str | None = None,
) -> dict[str, Any]:
    """Correct a stock quantity after a count or investigation.

    Exactly one of ``new_qty`` (the counted quantity) or ``delta``
    (the signed correction) must be given, with a reason that lands in
    the ledger note. The result may not drop below reserved units:
    promised stock cannot be adjusted away.
    """
    if (new_qty is None) == (delta is None):
        raise ValidationError("give exactly one of new quantity or delta")
    clean_kind = require_choice(kind, ADJUST_KINDS, field="movement kind")
    clean_reason = require_text(reason, field="reason")
    lot = lot_row(conn, lot_id)
    location = location_row(conn, location_code)
    ensure_location_writable(location)
    position = stock_dict(conn, lot_id, int(location["id"]))
    current = int(position["qty_units"])
    if new_qty is not None:
        target = require_non_negative_int(new_qty, field="new quantity")
    else:
        # A float or bool delta would otherwise write fractional units
        # into the integer ledger through SQLite type affinity.
        if isinstance(delta, bool) or not isinstance(delta, int):
            raise ValidationError(f"delta must be a whole number, got {delta!r}")
        target = current + delta
    correction = target - current
    if correction == 0:
        raise ValidationError(
            f"lot {lot['lot_code']} at {location['code']} already holds {current} "
            "units; the adjustment would change nothing"
        )
    if target < 0:
        raise ValidationError(
            f"adjusting lot {lot['lot_code']} at {location['code']} by {correction} "
            f"would leave {target} units"
        )
    if target < int(position["reserved_units"]):
        raise StateError(
            f"lot {lot['lot_code']} at {location['code']} has "
            f"{position['reserved_units']} reserved units; quantity cannot be "
            f"adjusted to {target} until reservations are released"
        )
    if correction > 0:
        ensure_temperature_compatible(conn, lot, location)
        ensure_capacity(conn, location, correction)
    with db_module.transaction(conn):
        if correction > 0:
            ensure_capacity(conn, location, correction)
        apply_stock_delta(conn, lot_id, int(location["id"]), correction)
        movement_id = record_movement(
            conn,
            kind=clean_kind,
            lot_id=lot_id,
            qty_units=correction,
            from_location_id=int(location["id"]) if correction < 0 else None,
            to_location_id=int(location["id"]) if correction > 0 else None,
            reference="",
            actor=actor,
            note=clean_reason,
        )
        record_lot_audit(
            conn,
            actor,
            "stock.adjust",
            lot_id,
            {
                "kind": clean_kind,
                "location": location["code"],
                "from_qty": current,
                "to_qty": target,
                "reason": clean_reason,
                "movement_id": movement_id,
            },
        )
    result = stock_dict(conn, lot_id, int(location["id"]))
    result["movement_id"] = movement_id
    result["correction_units"] = correction
    return result


def remove_stock(
    conn: sqlite3.Connection,
    *,
    lot_id: int,
    location_code: str,
    qty: int,
    kind: str = "dispose",
    reference: str = "",
    note: str = "",
    allow_reserved: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Remove units from a location: pick, ship, damage, or dispose.

    By default only unreserved units may leave. With
    ``allow_reserved=True`` the units take their reservation with them
    (``reserved_units`` drops by up to ``qty``), which is how allocated
    stock is picked and shipped against an order.
    """
    require_positive_int(qty, field="quantity")
    clean_kind = require_choice(kind, REMOVE_KINDS, field="movement kind")
    lot = lot_row(conn, lot_id)
    location = location_row(conn, location_code)
    ensure_location_writable(location)
    position = stock_dict(conn, lot_id, int(location["id"]))
    removable_key = "qty_units" if allow_reserved else "available_units"
    removable = int(position[removable_key])
    if qty > removable:
        raise InsufficientStockError(f"lot {lot['lot_code']} at {location['code']}", qty, removable)
    clean_reference = optional_text(reference, field="reference", max_length=120)
    clean_note = optional_text(note, field="note")
    reserved_released = min(qty, int(position["reserved_units"])) if allow_reserved else 0
    with db_module.transaction(conn):
        # Re-judge removability under the write lock; a concurrent
        # removal or reservation may have changed the position since
        # the check above.
        fresh = stock_dict(conn, lot_id, int(location["id"]))
        if qty > int(fresh[removable_key]):
            raise InsufficientStockError(
                f"lot {lot['lot_code']} at {location['code']}",
                qty,
                int(fresh[removable_key]),
            )
        reserved_released = min(qty, int(fresh["reserved_units"])) if allow_reserved else 0
        # Release the reservation first so reserved never exceeds on-hand.
        if reserved_released:
            conn.execute(
                "UPDATE stock SET reserved_units = reserved_units - ?, updated_at = ? "
                "WHERE lot_id = ? AND location_id = ?",
                (reserved_released, now_ts(), lot_id, location["id"]),
            )
        apply_stock_delta(conn, lot_id, int(location["id"]), -qty)
        movement_id = record_movement(
            conn,
            kind=clean_kind,
            lot_id=lot_id,
            qty_units=-qty,
            from_location_id=int(location["id"]),
            to_location_id=None,
            reference=clean_reference,
            actor=actor,
            note=clean_note,
        )
        record_lot_audit(
            conn,
            actor,
            "stock.remove",
            lot_id,
            {
                "kind": clean_kind,
                "location": location["code"],
                "qty_units": qty,
                "reserved_released": reserved_released,
                "movement_id": movement_id,
                "reference": clean_reference,
            },
        )
    result = stock_dict(conn, lot_id, int(location["id"]))
    result["movement_id"] = movement_id
    result["reserved_released"] = reserved_released
    return result
