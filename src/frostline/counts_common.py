"""Shared helpers for cycle counts, damage handling, and expiry work.

Three conventions run through this part of Frostline and are worth
stating once:

* **Lot references.** A lot code is unique per product, not globally,
  so operators may identify a lot by its numeric id, by a bare lot
  code when that code is unambiguous, or by the fully qualified
  ``CUSTOMER:SKU:LOT`` form. Ambiguity is an error that names the
  candidates instead of a silent guess.
* **Movement signs.** Each ``movements`` row is a signed delta
  attributed to exactly one location (positive at ``to_location_id``,
  negative at ``from_location_id``): a transfer between locations
  (quarantine move, expiry sweep) writes a ``-qty``/``+qty`` pair
  sharing one reference; stock leaving the building (dispose,
  return) records a negative quantity with only ``from_location_id``;
  a count correction records the signed variance at the counted
  location. See ``docs/data-model.md`` for the full convention.
* **Quarantine is a place, lot status is a summary.** Units are
  quarantined by physically sitting in a quarantine-kind location.
  A lot's status only becomes ``quarantine`` when *all* of its
  remaining stock sits in quarantine locations; a lot split between a
  pick face and quarantine stays ``available``, with the quarantined
  units identified by their location and the open damage event.
"""

from __future__ import annotations

import sqlite3

from frostline.db import fetch_all, fetch_one
from frostline.errors import NotFoundError, StateError
from frostline.inventory_common import record_move_pair, record_movement

__all__ = ["fetch_all", "fetch_one", "record_movement"]


def find_quarantine_location(
    conn: sqlite3.Connection, *, chamber_id: int, qty: int
) -> sqlite3.Row | None:
    """Best active quarantine location in a chamber for ``qty`` units.

    Prefers a location whose capacity can take the units (uncapacitated
    locations always qualify), then the emptiest, then code order, so
    repeated sweeps spread predictably instead of piling into one slot.
    """
    rows = fetch_all(
        conn,
        "SELECT locations.*, COALESCE(SUM(stock.qty_units), 0) AS occupancy "
        "FROM locations LEFT JOIN stock ON stock.location_id = locations.id "
        "WHERE locations.chamber_id = ? AND locations.kind = 'quarantine' "
        "AND locations.status = 'active' "
        "GROUP BY locations.id ORDER BY occupancy, locations.code",
        (chamber_id,),
    )
    for row in rows:
        capacity = int(row["capacity_units"])
        if capacity <= 0 or int(row["occupancy"]) + qty <= capacity:
            return row
    return None


def refresh_lot_status(conn: sqlite3.Connection, lot_id: int) -> str:
    """Recompute a lot's summary status from where its stock sits.

    Only ``available`` and ``quarantine`` lots are recomputed; damaged,
    expired, and depleted are decisions other flows own. A lot with no
    stock left becomes ``depleted``. A lot whose stock is entirely in
    quarantine locations becomes ``quarantine`` while it has open
    damage events (or already is quarantined); a lot released in place
    stays ``available`` even though its units have not been moved yet,
    because the release decision, not the shelf, is what changed.
    Anything else with stock is ``available``.
    """
    lot = conn.execute("SELECT status FROM lots WHERE id = ?", (lot_id,)).fetchone()
    if lot is None:
        raise NotFoundError("lot", lot_id)
    current = str(lot["status"])
    if current not in ("available", "quarantine"):
        return current
    row = conn.execute(
        "SELECT COALESCE(SUM(stock.qty_units), 0) AS total, "
        "COALESCE(SUM(CASE WHEN locations.kind = 'quarantine' "
        "THEN stock.qty_units ELSE 0 END), 0) AS quarantined "
        "FROM stock JOIN locations ON locations.id = stock.location_id "
        "WHERE stock.lot_id = ?",
        (lot_id,),
    ).fetchone()
    total = int(row["total"])
    quarantined = int(row["quarantined"])
    if total == 0:
        new_status = "depleted"
    elif quarantined == total and (current == "quarantine" or _has_open_damage(conn, lot_id)):
        new_status = "quarantine"
    else:
        new_status = "available"
    if new_status != current:
        conn.execute("UPDATE lots SET status = ? WHERE id = ?", (new_status, lot_id))
    return new_status


def _has_open_damage(conn: sqlite3.Connection, lot_id: int) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM damage_events WHERE lot_id = ? AND status = 'open'",
        (lot_id,),
    ).fetchone()
    return int(row["n"]) > 0


def move_units(
    conn: sqlite3.Connection,
    *,
    lot: sqlite3.Row,
    source: sqlite3.Row,
    target: sqlite3.Row,
    qty: int,
    kind: str,
    reference: str,
    actor: str | None,
    note: str = "",
) -> None:
    """Move unreserved units between locations with ledger + capacity checks.

    Ledger rows follow the warehouse-wide convention: a signed delta
    attributed to exactly one location, so a move writes a ``-qty``
    row at the source and a ``+qty`` row at the target sharing one
    reference. Stock can then be reconciled from the ledger alone.
    """
    if int(source["id"]) == int(target["id"]):
        return
    check_capacity(conn, target, qty)
    adjust_stock_qty(conn, lot_id=int(lot["id"]), location_id=int(source["id"]), delta=-qty)
    adjust_stock_qty(conn, lot_id=int(lot["id"]), location_id=int(target["id"]), delta=qty)
    record_move_pair(
        conn,
        kind=kind,
        lot_id=int(lot["id"]),
        qty=qty,
        from_location_id=int(source["id"]),
        to_location_id=int(target["id"]),
        reference=reference,
        actor=actor,
        note=note,
    )


def available_units(conn: sqlite3.Connection, *, lot_id: int, location_id: int) -> int:
    """Unreserved units of a lot at a location (0 when no stock row)."""
    row = stock_row(conn, lot_id=lot_id, location_id=location_id)
    if row is None:
        return 0
    return int(row["qty_units"]) - int(row["reserved_units"])


def require_open_damage_free(conn: sqlite3.Connection, lot_id: int, action: str) -> None:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM damage_events WHERE lot_id = ? AND status = 'open'",
        (lot_id,),
    ).fetchone()
    if int(row["n"]) > 0:
        raise StateError(
            f"cannot {action}: lot has {row['n']} open damage event(s); resolve them first"
        )


# Lot/location resolution lives in ``counts_lots`` and stock-row
# primitives in ``counts_stock`` (split for size); re-exported here
# so existing ``counts_common`` imports work.
from frostline.counts_lots import LOT_SELECT as LOT_SELECT  # noqa: E402, PLC0414
from frostline.counts_lots import audit_lot as audit_lot  # noqa: E402, PLC0414
from frostline.counts_lots import lot_label as lot_label  # noqa: E402, PLC0414
from frostline.counts_lots import resolve_location as resolve_location  # noqa: E402, PLC0414
from frostline.counts_lots import resolve_lot as resolve_lot  # noqa: E402, PLC0414
from frostline.counts_stock import adjust_stock_qty as adjust_stock_qty  # noqa: E402, PLC0414
from frostline.counts_stock import check_capacity as check_capacity  # noqa: E402, PLC0414
from frostline.counts_stock import location_occupancy as location_occupancy  # noqa: E402, PLC0414
from frostline.counts_stock import stock_row as stock_row  # noqa: E402, PLC0414
