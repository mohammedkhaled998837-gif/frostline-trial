"""Wave picking: the merged pick list and pick confirmation.

Split from :mod:`frostline.waves` at the point where a released wave
starts moving physical stock. The wave verifies an allocation
belongs to a member order, then delegates the pick itself to the
order fulfilment functions — stock decrement, allocation splitting,
lot integrity re-checks, short-pick write-off, and movements are
exactly the plain-order behaviour. Afterwards member and wave status
are re-derived from the order rows, so a wave completes itself when
the last member finishes.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db, orders_fulfilment
from frostline.errors import NotFoundError, StateError
from frostline.render import row_to_dict
from frostline.validation import require_positive_int
from frostline.waves_common import (
    _sync_wave,
    _wave_row,
    audit_wave,
    require_str,
)
from frostline.waves_schema import require_waves_schema

__all__ = [
    "cancel_wave",
    "complete_wave",
    "pick",
    "pick_list",
    "short_pick",
]


def pick_list(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    """Reserved allocations merged into location stops in walk order."""
    require_waves_schema(conn)
    wave = _wave_row(conn, number)
    if wave["status"] not in ("released", "picking"):
        raise StateError(f"wave {wave['number']} is {wave['status']}; release it before picking")
    rows = conn.execute(
        "SELECT a.id AS allocation_id, a.qty_units, o.reference AS order_reference, "
        "c.code AS customer_code, p.sku, p.name AS product_name, p.unit, "
        "l.lot_code, l.expiry_date, loc.id AS location_id, "
        "loc.code AS location_code, loc.aisle, loc.rack, loc.level, loc.position, "
        "ch.code AS chamber_code "
        "FROM allocations a "
        "JOIN order_lines ol ON ol.id = a.order_line_id "
        "JOIN orders o ON o.id = ol.order_id "
        "JOIN customers c ON c.id = o.customer_id "
        "JOIN wave_orders wo ON wo.order_id = o.id AND wo.wave_id = ? "
        "JOIN products p ON p.id = ol.product_id "
        "JOIN lots l ON l.id = a.lot_id "
        "JOIN locations loc ON loc.id = a.location_id "
        "JOIN chambers ch ON ch.id = loc.chamber_id "
        "WHERE a.status = 'reserved' AND wo.status IN ('reserved', 'picking') "
        "ORDER BY ch.code, loc.aisle, loc.rack, loc.level, loc.position, "
        "loc.code, o.reference, a.id",
        (wave["id"],),
    )
    stops: list[dict[str, Any]] = []
    for row in rows:
        entry = row_to_dict(row)
        if not stops or stops[-1]["location_id"] != entry["location_id"]:
            stops.append(
                {
                    "location_id": entry["location_id"],
                    "location_code": entry["location_code"],
                    "chamber_code": entry["chamber_code"],
                    "aisle": entry["aisle"],
                    "rack": entry["rack"],
                    "level": entry["level"],
                    "position": entry["position"],
                    "total_units": 0,
                    "lines": [],
                }
            )
        stops[-1]["lines"].append(entry)
        stops[-1]["total_units"] += int(entry["qty_units"])
    return {
        "wave": wave["number"],
        "status": wave["status"],
        "stops": stops,
        "stop_count": len(stops),
        "line_count": sum(len(stop["lines"]) for stop in stops),
        "total_units": sum(stop["total_units"] for stop in stops),
    }


def _member_order_for_allocation(
    conn: sqlite3.Connection, wave: sqlite3.Row, allocation_id: int
) -> str:
    row = conn.execute(
        "SELECT o.reference FROM allocations a "
        "JOIN order_lines ol ON ol.id = a.order_line_id "
        "JOIN orders o ON o.id = ol.order_id "
        "JOIN wave_orders wo ON wo.order_id = o.id AND wo.wave_id = ? "
        "WHERE a.id = ? AND wo.status IN ('reserved', 'picking')",
        (wave["id"], allocation_id),
    ).fetchone()
    if row is None:
        raise NotFoundError("wave allocation", f"{wave['number']}/{allocation_id}")
    return str(row["reference"])


def pick(
    conn: sqlite3.Connection,
    number: str,
    *,
    allocation_id: int,
    qty: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Pick one reserved allocation through the order fulfilment path.

    The wave check, membership check, and the pick itself run in one
    write transaction: a concurrent cancel either commits first (and
    this pick is refused on the cancelled wave) or waits and then
    sees the picked units. Checking first and picking later would
    let a cancelled wave pick stock.
    """
    require_waves_schema(conn)
    clean_id = require_positive_int(allocation_id, field="allocation")
    with db.transaction(conn):
        wave = _wave_row(conn, number)
        if wave["status"] not in ("released", "picking"):
            raise StateError(f"wave {wave['number']} is {wave['status']}; it is not picking")
        reference = _member_order_for_allocation(conn, wave, clean_id)
        orders_fulfilment.pick_allocation(
            conn, reference, allocation_id=clean_id, qty=qty, actor=actor
        )
        _sync_wave(conn, _wave_row(conn, number), actor=actor)
        audit_wave(
            conn,
            actor,
            "pick",
            wave["number"],
            {"order": reference, "allocation_id": clean_id, "qty": qty},
        )
    return _get_wave(conn, number)


def short_pick(
    conn: sqlite3.Connection,
    number: str,
    *,
    allocation_id: int,
    picked_qty: int,
    reason: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Short-pick one allocation, mirroring the plain order behaviour.

    Same transaction discipline as :func:`pick`: the wave and
    membership checks and the write-off are atomic against cancel.
    """
    require_waves_schema(conn)
    clean_id = require_positive_int(allocation_id, field="allocation")
    clean_reason = require_str(reason, field="reason")
    with db.transaction(conn):
        wave = _wave_row(conn, number)
        if wave["status"] not in ("released", "picking"):
            raise StateError(f"wave {wave['number']} is {wave['status']}; it is not picking")
        reference = _member_order_for_allocation(conn, wave, clean_id)
        orders_fulfilment.report_short_pick(
            conn,
            reference,
            allocation_id=clean_id,
            picked_qty=picked_qty,
            reason=clean_reason,
            actor=actor,
        )
        _sync_wave(conn, _wave_row(conn, number), actor=actor)
        audit_wave(
            conn,
            actor,
            "short_pick",
            wave["number"],
            {
                "order": reference,
                "allocation_id": clean_id,
                "picked_qty": picked_qty,
                "reason": clean_reason,
            },
        )
    return _get_wave(conn, number)


from frostline.waves_picking_lifecycle import _get_wave as _get_wave  # noqa: E402, PLC0414
from frostline.waves_picking_lifecycle import cancel_wave as cancel_wave  # noqa: E402, PLC0414
from frostline.waves_picking_lifecycle import complete_wave as complete_wave  # noqa: E402, PLC0414
