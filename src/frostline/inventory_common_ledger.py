"""Stock position and movement-ledger writes for inventory services.

Split from :mod:`frostline.inventory_common` (which re-exports these
names) so each module stays reviewable. Every on-hand change goes
through the guarded delta here and is paired with a signed ledger
row, so stock totals and the movement history cannot drift apart.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.errors import ConflictError, InsufficientStockError, ValidationError
from frostline.timeutil import now_ts
from frostline.validation import actor_name, require_code


def stock_row(conn: sqlite3.Connection, lot_id: int, location_id: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM stock WHERE lot_id = ? AND location_id = ?",
        (lot_id, location_id),
    ).fetchone()
    return row


def apply_stock_delta(conn: sqlite3.Connection, lot_id: int, location_id: int, delta: int) -> None:
    """Apply a signed on-hand delta, creating the stock row if needed.

    Callers validate the result beforehand, but that validation read
    state a concurrent writer may have changed; the guarded update
    re-judges it atomically so on-hand can never drop below the
    reserved quantity (or zero) and leak a CHECK-constraint error.
    """
    existing = stock_row(conn, lot_id, location_id)
    if existing is None:
        if delta < 0:
            raise InsufficientStockError(f"lot {lot_id}", -delta, 0)
        conn.execute(
            "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, "
            "updated_at) VALUES (?, ?, ?, 0, ?)",
            (lot_id, location_id, delta, now_ts()),
        )
    else:
        cursor = conn.execute(
            "UPDATE stock SET qty_units = qty_units + ?, updated_at = ? "
            "WHERE id = ? AND qty_units + ? >= reserved_units",
            (delta, now_ts(), existing["id"], delta),
        )
        if cursor.rowcount != 1:
            fresh = stock_row(conn, lot_id, location_id)
            available = (
                int(fresh["qty_units"]) - int(fresh["reserved_units"]) if fresh is not None else 0
            )
            raise InsufficientStockError(f"lot {lot_id}", -delta, max(0, available))


def require_unused_authorization(conn: sqlite3.Connection, authorization_number: str) -> str:
    """Validate a receiving authorization number and refuse a duplicate.

    Every receiving carries the authorization number from its delivery
    paperwork. The number is spent once: a receipt booked under it, or
    a ``receive`` movement already recorded under it, means this
    delivery was already received and receiving it again would
    double-count the goods. Returns the canonical (upper-cased)
    number to store as the movement reference.
    """
    if not authorization_number or not authorization_number.strip():
        raise ValidationError(
            "authorization_number is required for receiving: state the "
            "authorization number from the delivery paperwork"
        )
    number = require_code(authorization_number, field="authorization_number")
    receipt = conn.execute(
        "SELECT reference FROM receipts WHERE reference = ?", (number,)
    ).fetchone()
    movement = conn.execute(
        "SELECT id FROM movements WHERE kind = 'receive' AND reference = ? LIMIT 1",
        (number,),
    ).fetchone()
    if receipt is not None or movement is not None:
        raise ConflictError(
            f"authorization number {number} was already received; "
            "a duplicate receiving is refused so the goods are not "
            "counted twice. If part of this delivery was applied "
            "before the file was corrected, receive only the "
            "remaining rows under a new authorization number from "
            "the delivery paperwork"
        )
    return number


def record_movement(
    conn: sqlite3.Connection,
    *,
    kind: str,
    lot_id: int,
    qty_units: int,
    from_location_id: int | None,
    to_location_id: int | None,
    reference: str,
    actor: str | None,
    note: str,
    charge_receiving: bool = False,
) -> int:
    """Append one signed ledger row; see the convention in inventory.py.

    ``charge_receiving`` is the operator's explicit choice to price an
    opening balance as receiving; it is only meaningful on an
    ``opening`` row, and billing ignores it everywhere else.
    """
    cursor = conn.execute(
        "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
        "qty_units, reference, actor, note, created_at, charge_receiving) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            kind,
            lot_id,
            from_location_id,
            to_location_id,
            qty_units,
            reference,
            actor_name(actor),
            note,
            now_ts(),
            1 if charge_receiving and kind == "opening" else 0,
        ),
    )
    return int(cursor.lastrowid or 0)


def record_move_pair(
    conn: sqlite3.Connection,
    *,
    kind: str,
    lot_id: int,
    qty: int,
    from_location_id: int,
    to_location_id: int,
    reference: str,
    actor: str | None,
    note: str,
) -> tuple[int, int]:
    """Write the paired ``-qty`` / ``+qty`` ledger rows for a move."""
    ids = [
        record_movement(
            conn,
            kind=kind,
            lot_id=lot_id,
            qty_units=signed,
            from_location_id=from_location_id,
            to_location_id=to_location_id,
            reference=reference,
            actor=actor,
            note=note,
        )
        for signed in (-qty, qty)
    ]
    return ids[0], ids[1]


def record_lot_audit(
    conn: sqlite3.Connection,
    actor: str | None,
    action: str,
    lot_id: int,
    detail: dict[str, Any],
) -> None:
    """Append one audit entry for a lot inside the caller's transaction."""
    audit.record(conn, actor, action, "lot", lot_id, detail)
