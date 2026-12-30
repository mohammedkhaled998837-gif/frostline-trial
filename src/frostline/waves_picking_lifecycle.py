"""Wave closing: completion and cancellation.

Split from :mod:`frostline.waves_picking` (which re-exports these
names) so each module stays reviewable. A wave closes only once
every member order is done or removed, and it can be cancelled only
before any units are picked; member orders and their reservations
are left untouched either way.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.errors import StateError
from frostline.timeutil import now_ts
from frostline.validation import optional_text
from frostline.waves_common import (
    _complete_wave_row,
    _member_units,
    _members,
    _sync_wave,
    _wave_dict,
    _wave_row,
    audit_wave,
    require_str,
)
from frostline.waves_schema import require_waves_schema


def _get_wave(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    return _wave_dict(conn, _wave_row(conn, number))


def complete_wave(
    conn: sqlite3.Connection, number: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Close a wave once every member is done or removed."""
    require_waves_schema(conn)
    with db.transaction(conn):
        wave = _wave_row(conn, number)
        if wave["status"] in ("completed", "cancelled"):
            raise StateError(f"wave {wave['number']} is already {wave['status']}")
        _sync_wave(conn, wave, actor=actor)
        wave = _wave_row(conn, number)
        if wave["status"] == "completed":
            return _get_wave(conn, number)
        members = [m for m in _members(conn, int(wave["id"])) if m["status"] != "removed"]
        if not members:
            raise StateError(f"wave {wave['number']} has no active orders; cancel it instead")
        blockers = [m for m in members if m["status"] != "done"]
        if blockers:
            names = ", ".join(f"{m['order_reference']} ({m['status']})" for m in blockers)
            raise StateError(f"wave {wave['number']} cannot complete; open: {names}")
        _complete_wave_row(conn, wave, actor=actor, orders_done=len(members))
    return _get_wave(conn, number)


def cancel_wave(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Cancel a wave; member orders and reservations are untouched."""
    require_waves_schema(conn)
    clean_reason = optional_text(
        require_str(reason, field="reason") if reason is not None else None, field="reason"
    )
    with db.transaction(conn):
        wave = _wave_row(conn, number)
        if wave["status"] in ("completed", "cancelled"):
            raise StateError(f"wave {wave['number']} is already {wave['status']}")
        members = [m for m in _members(conn, int(wave["id"])) if m["status"] != "removed"]
        picked = sum(_member_units(conn, int(m["order_id"]))["qty_picked"] for m in members)
        if picked > 0:
            raise StateError(
                f"wave {wave['number']} already has {picked} picked units; "
                "finish the walk instead of cancelling it"
            )
        conn.execute(
            "UPDATE wave_orders SET status = 'removed', removed_at = ?, "
            "remove_reason = 'wave cancelled' WHERE wave_id = ? AND status != 'removed'",
            (now_ts(), wave["id"]),
        )
        conn.execute(
            "UPDATE picking_waves SET status = 'cancelled', cancelled_at = ?, "
            "cancel_reason = ? WHERE id = ?",
            (now_ts(), clean_reason, wave["id"]),
        )
        audit_wave(
            conn,
            actor,
            "cancel",
            wave["number"],
            {"reason": clean_reason, "orders_released": len(members)},
        )
    return _get_wave(conn, number)
