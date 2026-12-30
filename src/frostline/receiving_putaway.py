"""Unloading a receipt: stock putaway and damaged goods.

Receiving a line creates (or tops up) the expiry-dated lot and puts
good units into a storage location whose chamber matches the product's
temperature class, with free capacity. Damaged units go to a sibling
``-DMG`` lot in a quarantine location with a damage event, or are
counted on the line only when no quarantine location is given. The
location, lot, and stock primitives live in
:mod:`frostline.receiving_stock` (re-exported below); see
:mod:`frostline.receiving_core` for the reasoning.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, ValidationError
from frostline.receiving_core import (
    DAMAGED_LOT_SUFFIX,
    line_row,
    line_summary,
    receipt_row,
    receipt_summary,
    require_status,
    validate_expiry,
)
from frostline.timeutil import now_ts
from frostline.validation import actor_name, require_non_negative_int, require_text


def _apply_good_units(
    conn: sqlite3.Connection,
    *,
    receipt: sqlite3.Row,
    line: sqlite3.Row,
    qty: int,
    location_code: str,
    actor: str | None,
) -> dict[str, Any]:
    location = _location_row(conn, location_code)
    _check_location(
        conn,
        location,
        sku=str(line["sku"]),
        temp_class=str(line["temp_class"]),
        allowed_chamber_kinds=line["allowed_chamber_kinds"],
        qty=qty,
        damaged=False,
    )
    lot = _get_or_create_lot(
        conn,
        product_id=int(line["product_id"]),
        lot_code=str(line["lot_code"]),
        expiry_date=str(line["expiry_date"]),
        damaged=False,
    )
    _add_stock(conn, lot_id=int(lot["id"]), location_id=int(location["id"]), qty=qty)
    _movement(
        conn,
        kind="receive",
        lot_id=int(lot["id"]),
        to_location_id=int(location["id"]),
        qty=qty,
        reference=str(receipt["reference"]),
        actor=actor,
        note=f"Receipt {receipt['reference']} line {line['id']}",
    )
    conn.execute(
        "UPDATE receipt_lines SET received_qty = received_qty + ?, location_id = ? WHERE id = ?",
        (qty, int(location["id"]), int(line["id"])),
    )
    return {"lot_code": str(lot["lot_code"]), "location_code": str(location["code"])}


def _apply_damaged_units(
    conn: sqlite3.Connection,
    *,
    receipt: sqlite3.Row,
    line: sqlite3.Row,
    qty: int,
    damaged_location_code: str | None,
    damage_reason: str,
    actor: str | None,
) -> dict[str, Any]:
    """Count damaged units; stock them quarantined if a location is given."""
    conn.execute(
        "UPDATE receipt_lines SET damaged_qty = damaged_qty + ? WHERE id = ?",
        (qty, int(line["id"])),
    )
    if damaged_location_code is None:
        return {"damaged_lot_code": "", "damaged_location_code": ""}
    location = _location_row(conn, damaged_location_code)
    _check_location(
        conn,
        location,
        sku=str(line["sku"]),
        temp_class=str(line["temp_class"]),
        allowed_chamber_kinds=line["allowed_chamber_kinds"],
        qty=qty,
        damaged=True,
    )
    damaged_lot_code = f"{line['lot_code']}{DAMAGED_LOT_SUFFIX}"
    lot = _get_or_create_lot(
        conn,
        product_id=int(line["product_id"]),
        lot_code=damaged_lot_code,
        expiry_date=str(line["expiry_date"]),
        damaged=True,
    )
    _add_stock(conn, lot_id=int(lot["id"]), location_id=int(location["id"]), qty=qty)
    _movement(
        conn,
        kind="damage",
        lot_id=int(lot["id"]),
        to_location_id=int(location["id"]),
        qty=qty,
        reference=str(receipt["reference"]),
        actor=actor,
        note=f"Damaged on receipt {receipt['reference']} line {line['id']}",
    )
    reason = f"Damaged on receipt {receipt['reference']}"
    if damage_reason.strip():
        reason = f"{reason}: {require_text(damage_reason, field='damage_reason')}"
    conn.execute(
        "INSERT INTO damage_events (lot_id, location_id, qty_units, reason, "
        "disposition, status, reported_by, reported_at) "
        "VALUES (?, ?, ?, ?, 'quarantine', 'open', ?, ?)",
        (int(lot["id"]), int(location["id"]), qty, reason, actor_name(actor), now_ts()),
    )
    return {
        "damaged_lot_code": damaged_lot_code,
        "damaged_location_code": str(location["code"]),
    }


def receive_line(
    conn: sqlite3.Connection,
    *,
    reference: str,
    line_id: int,
    qty: int = 0,
    damaged_qty: int = 0,
    location_code: str | None = None,
    damaged_location_code: str | None = None,
    damage_reason: str = "",
    allow_over: bool = False,
    allow_expired: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Receive good and/or damaged units against one receipt line.

    Good units require a putaway ``location_code`` in a chamber that
    matches the product's temperature class, with free capacity.
    Receiving more than expected -- good plus damaged -- is rejected
    unless ``allow_over`` is set. Goods whose lot expiry has passed
    since booking are rejected unless ``allow_expired`` is set.
    The whole operation is one transaction: a rejected putaway counts
    nothing, not even the damaged units reported alongside it.
    """
    good = require_non_negative_int(qty, field="qty")
    damaged = require_non_negative_int(damaged_qty, field="damaged_qty")
    if good == 0 and damaged == 0:
        raise ValidationError("nothing to receive: pass qty and/or damaged_qty above zero")
    if good > 0 and not location_code:
        raise ValidationError("location_code is required when receiving good units")
    if good == 0 and location_code:
        raise ValidationError("location_code given but qty is zero; check the quantities")
    if damaged == 0 and damaged_location_code:
        raise ValidationError(
            "damaged_location_code given but damaged_qty is zero; check the quantities"
        )
    with db_module.transaction(conn):
        receipt = receipt_row(conn, reference)
        require_status(receipt, ("receiving",), "receive against")
        line = line_row(conn, int(receipt["id"]), line_id)
        validate_expiry(str(line["expiry_date"]), allow_expired=allow_expired)
        counted = int(line["received_qty"]) + int(line["damaged_qty"])
        if counted + good + damaged > int(line["expected_qty"]) and not allow_over:
            raise ConflictError(
                f"line {line_id} ({line['sku']} lot {line['lot_code']}) expects "
                f"{line['expected_qty']} units and {counted} are already counted; "
                f"receiving {good + damaged} more would over-receive -- "
                "pass allow_over if the extra goods are really being accepted"
            )
        result: dict[str, Any] = {
            "reference": str(receipt["reference"]),
            "lot_code": str(line["lot_code"]),
            "location_code": "",
            "damaged_lot_code": "",
            "damaged_location_code": "",
        }
        if good > 0 and location_code is not None:
            result.update(
                _apply_good_units(
                    conn,
                    receipt=receipt,
                    line=line,
                    qty=good,
                    location_code=location_code,
                    actor=actor,
                )
            )
        if damaged > 0:
            result.update(
                _apply_damaged_units(
                    conn,
                    receipt=receipt,
                    line=line,
                    qty=damaged,
                    damaged_location_code=damaged_location_code,
                    damage_reason=damage_reason,
                    actor=actor,
                )
            )
        audit.record(
            conn,
            actor=actor,
            action="receipt.receive",
            entity="receipt",
            entity_id=receipt["reference"],
            detail={
                "line_id": line_id,
                "sku": str(line["sku"]),
                "qty": good,
                "damaged_qty": damaged,
                "location": result["location_code"],
                "damaged_location": result["damaged_location_code"],
                "allow_over": allow_over,
            },
        )
        result["line"] = line_summary(line_row(conn, int(receipt["id"]), line_id))
        result["progress_percent"] = receipt_summary(conn, receipt)["progress_percent"]
        return result


# Location, lot, and stock primitives live in receiving_stock
# (split for size); re-exported here so existing imports of
# these helpers from receiving_putaway keep working.
from frostline.receiving_stock import (  # noqa: E402
    _add_stock,
    _check_location,
    _location_row,
    _movement,
)
from frostline.receiving_stock import _get_or_create_lot as _get_or_create_lot  # noqa: E402, PLC0414
