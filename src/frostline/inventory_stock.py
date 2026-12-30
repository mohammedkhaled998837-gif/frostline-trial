"""Physical stock operations and the movement ledger writes.

Every quantity change writes a signed row to the ``movements`` ledger
in the same transaction as the stock update, following the sign
convention documented in :mod:`frostline.inventory`: a positive
``qty_units`` adds stock at ``to_location_id``, a negative one removes
stock at ``from_location_id``, and a move writes the paired ``-qty`` /
``+qty`` rows sharing one reference.

Split out of :mod:`frostline.inventory`, which re-exports these
operations so callers keep one entry point. Corrections and removals
live in :mod:`frostline.inventory_stock_adjustments` and are
re-exported here; reservations live in
:mod:`frostline.inventory_reservations`.

A location under an active quarantine hold takes no stock in or
out: the register's fence is consulted inside the write
transaction, before any delta is applied. The chamber access and
location access fences are consulted the same way, so a fenced
chamber or location takes no putaway and no movement in or out.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.chamberhold import refuse_if_access_held
from frostline.errors import InsufficientStockError, StateError, ValidationError
from frostline.inventory_common import (
    ADD_KINDS,
    apply_stock_delta,
    ensure_capacity,
    ensure_location_writable,
    ensure_temperature_compatible,
    location_row,
    lot_row,
    record_lot_audit,
    record_move_pair,
    record_movement,
    require_unused_authorization,
    stock_dict,
)
from frostline.locationhold import refuse_if_location_held
from frostline.quarantine import refuse_if_quarantined
from frostline.validation import optional_text, require_choice, require_positive_int

__all__ = ["add_stock", "adjust_stock", "move_stock", "remove_stock"]


def _ensure_lot_receivable(lot: sqlite3.Row) -> None:
    if lot["status"] not in ("available", "quarantine"):
        raise StateError(f"lot {lot['lot_code']} is {lot['status']} and cannot receive stock")


def add_stock(
    conn: sqlite3.Connection,
    *,
    lot_id: int,
    location_code: str,
    qty: int,
    kind: str = "opening",
    reference: str = "",
    note: str = "",
    charge_receiving: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Add units of a lot at a location (receiving, opening, putaway).

    A ``receive`` is a delivery unloading and must be stated as such:
    ``reference`` is its authorization number, required and spent
    once, so the same delivery cannot be received twice. The default
    ``opening`` balance stands on its own and is charged receiving
    fees only when the operator passes ``charge_receiving``. Enforces
    location capacity, location
    and chamber status, and temperature-class compatibility between
    product and chamber.
    """
    require_positive_int(qty, field="quantity")
    clean_kind = require_choice(kind, ADD_KINDS, field="movement kind")
    if charge_receiving and clean_kind != "opening":
        raise ValidationError(
            "charge_receiving only applies to an opening balance; "
            "receiving is already charged as receiving"
        )
    lot = lot_row(conn, lot_id)
    _ensure_lot_receivable(lot)
    location = location_row(conn, location_code)
    ensure_location_writable(location)
    ensure_temperature_compatible(conn, lot, location)
    ensure_capacity(conn, location, qty)
    clean_reference = optional_text(reference, field="reference", max_length=120)
    if clean_kind == "opening" and not clean_reference:
        clean_reference = "OPENING-STOCK"
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        if clean_kind == "receive":
            # The reference is the delivery's authorization number,
            # judged under the write lock so two doors cannot spend
            # the same number at once.
            clean_reference = require_unused_authorization(conn, clean_reference)
        refuse_if_quarantined(conn, str(location["code"]))
        refuse_if_location_held(conn, str(location["code"]))
        refuse_if_access_held(conn, str(location["chamber_code"]))
        # Re-judge capacity under the write lock: the check above may
        # have raced a concurrent putaway into the same location.
        ensure_capacity(conn, location, qty)
        apply_stock_delta(conn, lot_id, int(location["id"]), qty)
        movement_id = record_movement(
            conn,
            kind=clean_kind,
            lot_id=lot_id,
            qty_units=qty,
            from_location_id=None,
            to_location_id=int(location["id"]),
            reference=clean_reference,
            actor=actor,
            note=clean_note,
            charge_receiving=charge_receiving,
        )
        record_lot_audit(
            conn,
            actor,
            "stock.add",
            lot_id,
            {
                "kind": clean_kind,
                "location": location["code"],
                "qty_units": qty,
                "movement_id": movement_id,
                "reference": clean_reference,
                "charge_receiving": charge_receiving,
            },
        )
    result = stock_dict(conn, lot_id, int(location["id"]))
    result["movement_id"] = movement_id
    return result


def move_stock(
    conn: sqlite3.Connection,
    *,
    lot_id: int,
    from_location_code: str,
    to_location_code: str,
    qty: int,
    reference: str = "",
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Move unreserved units of a lot between two locations.

    Writes the paired ``-qty`` / ``+qty`` ledger rows described in the
    module docstring. Reserved units stay where they were promised.
    """
    require_positive_int(qty, field="quantity")
    lot = lot_row(conn, lot_id)
    source = location_row(conn, from_location_code)
    destination = location_row(conn, to_location_code)
    if source["id"] == destination["id"]:
        raise ValidationError(f"source and destination are both {source['code']}; nothing to move")
    ensure_location_writable(source)
    ensure_location_writable(destination)
    ensure_temperature_compatible(conn, lot, destination)
    position = stock_dict(conn, lot_id, int(source["id"]))
    if qty > position["available_units"]:
        raise InsufficientStockError(
            f"lot {lot['lot_code']} at {source['code']}",
            qty,
            int(position["available_units"]),
        )
    ensure_capacity(conn, destination, qty)
    clean_reference = optional_text(reference, field="reference", max_length=120)
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        refuse_if_quarantined(conn, str(source["code"]))
        refuse_if_quarantined(conn, str(destination["code"]))
        refuse_if_location_held(conn, str(source["code"]))
        refuse_if_location_held(conn, str(destination["code"]))
        refuse_if_access_held(conn, str(source["chamber_code"]))
        refuse_if_access_held(conn, str(destination["chamber_code"]))
        ensure_capacity(conn, destination, qty)
        apply_stock_delta(conn, lot_id, int(source["id"]), -qty)
        apply_stock_delta(conn, lot_id, int(destination["id"]), qty)
        out_id, in_id = record_move_pair(
            conn,
            kind="move",
            lot_id=lot_id,
            qty=qty,
            from_location_id=int(source["id"]),
            to_location_id=int(destination["id"]),
            reference=clean_reference,
            actor=actor,
            note=clean_note,
        )
        record_lot_audit(
            conn,
            actor,
            "stock.move",
            lot_id,
            {
                "from": source["code"],
                "to": destination["code"],
                "qty_units": qty,
                "movement_ids": [out_id, in_id],
                "reference": clean_reference,
            },
        )
    return {
        "lot_id": lot_id,
        "lot_code": lot["lot_code"],
        "from": stock_dict(conn, lot_id, int(source["id"])),
        "to": stock_dict(conn, lot_id, int(destination["id"])),
        "movement_ids": [out_id, in_id],
    }


# Corrections and removals live in ``inventory_stock_adjustments``
# (split for size); re-exported here so callers see one stock module.
from frostline.inventory_stock_adjustments import adjust_stock, remove_stock  # noqa: E402
