"""Applying prepared transfer arrivals to stock.

Split from :mod:`frostline.sites_arrivals` (which re-exports these
names); the landing and damage-booking half of an arrival.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.inventory_common import apply_stock_delta, record_movement
from frostline.timeutil import now_ts


def _land(
    conn: sqlite3.Connection,
    lot: sqlite3.Row,
    location: sqlite3.Row,
    qty: int,
    *,
    reference: str,
    actor: str | None,
    note: str,
) -> None:
    """Put arrived units into stock with their ledger row."""
    apply_stock_delta(conn, int(lot["id"]), int(location["id"]), qty)
    record_movement(
        conn,
        kind="move",
        lot_id=int(lot["id"]),
        qty_units=qty,
        from_location_id=None,
        to_location_id=int(location["id"]),
        reference=reference,
        actor=actor,
        note=note,
    )


def _apply_arrival(
    conn: sqlite3.Connection,
    transfer: sqlite3.Row,
    entry: dict[str, Any],
    *,
    reason: str,
    actor: str | None,
) -> None:
    lot, destination = entry["lot"], entry["destination"]
    quarantine, received, damaged = entry["quarantine"], entry["received"], entry["damaged"]
    reference = str(transfer["reference"])
    if received > 0:
        _land(
            conn,
            lot,
            destination,
            received,
            reference=reference,
            actor=actor,
            note="site transfer arrival",
        )
    if damaged > 0:
        if quarantine is not None:
            _land(
                conn,
                lot,
                quarantine,
                damaged,
                reference=reference,
                actor=actor,
                note="site transfer arrival, damaged to quarantine",
            )
        conn.execute(
            "INSERT INTO damage_events (lot_id, location_id, qty_units, reason, "
            "disposition, status, reported_by, reported_at) "
            "VALUES (?, ?, ?, ?, ?, 'open', ?, ?)",
            (
                lot["id"],
                (quarantine or destination)["id"],
                damaged,
                reason,
                "quarantine" if quarantine is not None else "dispose",
                actor or "operator",
                now_ts(),
            ),
        )
    conn.execute(
        "UPDATE site_transfer_lines SET qty_received = qty_received + ?, "
        "qty_damaged = qty_damaged + ? WHERE id = ?",
        (received, damaged, entry["line"]["id"]),
    )
