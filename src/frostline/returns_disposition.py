"""Return disposition appliers: restock, quarantine proof, dispose.

Split from :mod:`frostline.returns_inspection` (which owns input
validation and the per-line inspection entry point) so each module
stays reviewable. Restocking moves units from the quarantine lot
into a sibling ``-RST`` available lot; disposing writes them off
with a ledger row and a resolved damage event. Every disposition
first proves the units are still present and unreserved in the
quarantine lot.
"""

from __future__ import annotations

import sqlite3

from frostline.counts_common import adjust_stock_qty, refresh_lot_status
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.inventory_common import (
    ensure_capacity,
    ensure_location_writable,
    ensure_temperature_compatible,
    location_row,
    record_movement,
)
from frostline.receiving_core import GOOD_LOCATION_KINDS
from frostline.timeutil import now_ts
from frostline.validation import actor_name


def _take_from_lot(
    conn: sqlite3.Connection, lot_id: int, qty: int
) -> list[tuple[sqlite3.Row, int]]:
    """Plan taking ``qty`` unreserved units across a lot's stock rows."""
    rows = conn.execute(
        "SELECT stock.*, locations.code AS location_code FROM stock "
        "JOIN locations ON locations.id = stock.location_id "
        "WHERE stock.lot_id = ? AND stock.qty_units > stock.reserved_units "
        "ORDER BY locations.code",
        (lot_id,),
    ).fetchall()
    plan: list[tuple[sqlite3.Row, int]] = []
    remaining = qty
    for row in rows:
        if remaining == 0:
            break
        take = min(remaining, int(row["qty_units"]) - int(row["reserved_units"]))
        plan.append((row, take))
        remaining -= take
    if remaining > 0:
        raise StateError(
            f"lot {lot_id} holds {qty - remaining} unreserved units; "
            f"cannot disposition {qty} (stock may have been moved or reserved)"
        )
    return plan


def _restock_lot(conn: sqlite3.Connection, rma: sqlite3.Row, line: sqlite3.Row, expiry: str) -> int:
    lot_code = f"{rma['number']}-L{line['id']}-RST"
    existing = conn.execute(
        "SELECT * FROM lots WHERE product_id = ? AND lot_code = ?",
        (line["product_id"], lot_code),
    ).fetchone()
    if existing is not None:
        if str(existing["expiry_date"]) != expiry:
            raise ConflictError(
                f"restocked lot {lot_code} already carries expiry "
                f"{existing['expiry_date']}, not {expiry}; one lot, one date"
            )
        if str(existing["status"]) not in ("available", "depleted"):
            raise StateError(
                f"restocked lot {lot_code} is {existing['status']} and cannot take more units"
            )
        if str(existing["status"]) == "depleted":
            conn.execute("UPDATE lots SET status = 'available' WHERE id = ?", (existing["id"],))
        return int(existing["id"])
    cursor = conn.execute(
        "INSERT INTO lots (product_id, lot_code, expiry_date, received_at, status, "
        "created_at) VALUES (?, ?, ?, ?, 'available', ?)",
        (line["product_id"], lot_code, expiry, now_ts(), now_ts()),
    )
    return int(cursor.lastrowid or 0)


def _restock_target(
    conn: sqlite3.Connection, lot_id: int, location_code: str, qty: int
) -> sqlite3.Row:
    """Resolve and validate a restock putaway location inside the txn."""
    target = location_row(conn, location_code)
    if str(target["kind"]) not in GOOD_LOCATION_KINDS:
        raise ValidationError(
            f"restocked units cannot go to {target['code']} "
            f"({target['kind']} location); use a pallet, shelf, or bulk location"
        )
    ensure_location_writable(target)
    lot = conn.execute("SELECT * FROM lots WHERE id = ?", (lot_id,)).fetchone()
    ensure_temperature_compatible(conn, lot, target)
    ensure_capacity(conn, target, qty)
    return target


def _apply_restock(
    conn: sqlite3.Connection,
    rma: sqlite3.Row,
    line: sqlite3.Row,
    *,
    qty: int,
    expiry: str,
    target: sqlite3.Row | None,
    actor: str | None,
) -> None:
    """Move units from the quarantine lot to the available -RST lot."""
    lot_id = int(line["lot_id"])
    plan = _take_from_lot(conn, lot_id, qty)
    restock_lot_id = _restock_lot(conn, rma, line, expiry)
    for stock, take in plan:
        source_id = int(stock["location_id"])
        dest_id = int(target["id"]) if target is not None else source_id
        adjust_stock_qty(conn, lot_id=lot_id, location_id=source_id, delta=-take)
        adjust_stock_qty(conn, lot_id=restock_lot_id, location_id=dest_id, delta=take)
        for moved_lot, signed in ((lot_id, -take), (restock_lot_id, take)):
            record_movement(
                conn,
                kind="return",
                lot_id=moved_lot,
                qty_units=signed,
                from_location_id=source_id,
                to_location_id=dest_id,
                reference=str(rma["number"]),
                actor=actor,
                note=f"Restocked after inspection under {rma['number']}",
            )
    conn.execute(
        "UPDATE return_lines SET restocked_qty = restocked_qty + ?, "
        "restock_lot_id = ?, expiry_date = ? WHERE id = ?",
        (qty, restock_lot_id, expiry, line["id"]),
    )
    refresh_lot_status(conn, lot_id)


def _apply_dispose(
    conn: sqlite3.Connection,
    rma: sqlite3.Row,
    line: sqlite3.Row,
    *,
    qty: int,
    reason: str,
    actor: str | None,
) -> None:
    """Write units off with a ledger row and a resolved damage event."""
    lot_id = int(line["lot_id"])
    for stock, take in _take_from_lot(conn, lot_id, qty):
        source_id = int(stock["location_id"])
        adjust_stock_qty(conn, lot_id=lot_id, location_id=source_id, delta=-take)
        record_movement(
            conn,
            kind="dispose",
            lot_id=lot_id,
            qty_units=-take,
            from_location_id=source_id,
            to_location_id=None,
            reference=str(rma["number"]),
            actor=actor,
            note=f"Disposed after inspection under {rma['number']}: {reason}",
        )
        conn.execute(
            "INSERT INTO damage_events (lot_id, location_id, qty_units, "
            "reason, disposition, status, reported_by, reported_at, "
            "resolved_at, resolution_note) VALUES (?, ?, ?, ?, 'dispose', "
            "'resolved', ?, ?, ?, ?)",
            (
                lot_id,
                source_id,
                take,
                f"Return {rma['number']} inspection: {reason}",
                actor_name(actor),
                now_ts(),
                now_ts(),
                "Disposed at return inspection",
            ),
        )
    conn.execute(
        "UPDATE return_lines SET disposed_qty = disposed_qty + ?, "
        "disposition_note = ? WHERE id = ?",
        (qty, reason, line["id"]),
    )
    refresh_lot_status(conn, lot_id)
