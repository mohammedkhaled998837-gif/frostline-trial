"""Reservations: promises against available stock.

Reservations change ``reserved_units`` only: they are promises, not
physical movement, so they are audited but never enter the movement
ledger. Available units are always ``qty_units - reserved_units``.

Split out of :mod:`frostline.inventory`, which re-exports
``reserve_units`` and ``release_units`` so callers keep one entry
point.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any, TypedDict

from frostline import db as db_module
from frostline.errors import InsufficientStockError, StateError
from frostline.inventory_common import (
    ensure_location_writable,
    location_row,
    lot_row,
    record_lot_audit,
    stock_dict,
    stock_row,
)
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_positive_int

if TYPE_CHECKING:
    from typing_extensions import Unpack


def _adjust_reservation(  # noqa: PLR0917 - positional mirror of the public pair
    conn: sqlite3.Connection,
    lot_id: int,
    location_code: str,
    qty: int,
    reference: str,
    actor: str | None,
    reserving: bool,
) -> dict[str, Any]:
    """Reserve or release units under one guarded update.

    The availability/reserved check reads state a concurrent writer
    may have changed since, so the UPDATE re-judges it atomically in
    its WHERE clause: two reserves cannot over-promise, and two
    releases cannot free the same units twice. A lost race re-reads
    the fresh position for the error message.
    """
    require_positive_int(qty, field="quantity")
    lot = lot_row(conn, lot_id)
    if reserving and lot["status"] != "available":
        raise StateError(f"lot {lot['lot_code']} is {lot['status']} and cannot be reserved")
    location = location_row(conn, location_code)
    if reserving:
        ensure_location_writable(location)

    def shortfall() -> Exception:
        if reserving:
            position = stock_dict(conn, lot_id, int(location["id"]))
            return InsufficientStockError(
                f"lot {lot['lot_code']} at {location['code']}",
                qty,
                int(position["available_units"]),
            )
        row = stock_row(conn, lot_id, int(location["id"]))
        reserved = int(row["reserved_units"]) if row is not None else 0
        return StateError(
            f"lot {lot['lot_code']} at {location['code']} has {reserved} reserved "
            f"units; cannot release {qty}"
        )

    if reserving:
        position = stock_dict(conn, lot_id, int(location["id"]))
        if qty > int(position["available_units"]):
            raise shortfall()
    else:
        row = stock_row(conn, lot_id, int(location["id"]))
        reserved = int(row["reserved_units"]) if row is not None else 0
        if qty > reserved:
            raise shortfall()
    clean_reference = optional_text(reference, field="reference", max_length=120)
    sign = "+" if reserving else "-"
    guard = "qty_units - reserved_units >= ?" if reserving else "reserved_units >= ?"
    with db_module.transaction(conn):
        cursor = conn.execute(
            f"UPDATE stock SET reserved_units = reserved_units {sign} ?, updated_at = ? "  # noqa: S608
            f"WHERE lot_id = ? AND location_id = ? AND {guard}",
            (qty, now_ts(), lot_id, location["id"], qty),
        )
        if cursor.rowcount != 1:
            raise shortfall()
        record_lot_audit(
            conn,
            actor,
            "stock.reserve" if reserving else "stock.release",
            lot_id,
            {"location": location["code"], "qty_units": qty, "reference": clean_reference},
        )
    return stock_dict(conn, lot_id, int(location["id"]))


class _ReservationRequired(TypedDict):
    lot_id: int
    location_code: str
    qty: int


class ReservationKwargs(_ReservationRequired, total=False):
    """The reserve/release keyword shape, named once for the pair."""

    reference: str
    actor: str | None


def reserve_units(conn: sqlite3.Connection, **kwargs: Unpack[ReservationKwargs]) -> dict[str, Any]:
    """Promise available units of a lot at a location to an order.

    Only lots in available status can be reserved; quarantined,
    damaged, and expired stock is invisible to allocation.
    """
    return _adjust_reservation(
        conn,
        kwargs["lot_id"],
        kwargs["location_code"],
        kwargs["qty"],
        kwargs.get("reference", ""),
        kwargs.get("actor"),
        True,
    )


def release_units(conn: sqlite3.Connection, **kwargs: Unpack[ReservationKwargs]) -> dict[str, Any]:
    """Cancel a reservation, returning units to the available pool."""
    return _adjust_reservation(
        conn,
        kwargs["lot_id"],
        kwargs["location_code"],
        kwargs["qty"],
        kwargs.get("reference", ""),
        kwargs.get("actor"),
        False,
    )
