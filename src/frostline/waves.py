"""Picking waves: several orders picked in one warehouse walk.

Lifecycle: ``planned -> released -> picking -> completed``, with
cancellation from planned or released (and from picking only while
nothing has actually been picked yet). Planning and reads live in
:mod:`frostline.waves_planning`, picking itself in
:mod:`frostline.waves_picking`; both are re-exported here so callers
have one import point for the whole wave lifecycle. This module owns
wave membership: adding and removing orders.

How waves compose with orders — the wave owns no stock:

- Orders join a planned wave while ``draft`` or ``confirmed``. An
  order sits in at most one open wave, enforced by a partial unique
  index as well as a service check that names the holding wave.
- Releasing confirms every draft member through the existing order
  confirmation path, so FEFO allocation, the credit guard, and the
  all-or-nothing reservation rule are exactly the plain-order rules.
  Each order confirms in its own transaction: one short order is
  recorded ``failed`` with its reason and stays draft, while the
  rest of the wave reserves normally. Releasing again retries the
  failed members (after stock arrives, say) without touching the
  ones already reserved. Confirmed members already hold their
  reservations, so release simply adopts them; a confirmed member
  that was short-allocated earlier reports its short units honestly
  instead of pretending to be whole.
- The pick list merges every member's reserved allocations into
  location stops in walk order (chamber, aisle, rack, level,
  position), so the picker visits each slot once for the whole wave.
- Picking and short-picking delegate to the order fulfilment
  functions, which own stock decrement, allocation splitting, lot
  integrity re-checks, and movements. The wave only verifies the
  allocation belongs to a member order and then re-derives member
  and wave status from the order rows.
- A member is ``done`` when its order is packed, shipped, or
  delivered, or fully picked with nothing left reserved. The wave
  completes itself when every member is done or removed (with at
  least one done); an explicit completion checks the same rule.
  Removing a member never cancels the order or its reservations —
  it only takes the order out of this wave's walk.
- On release, when the labour tables exist, one open ``pick`` task
  is raised for the wave so a dispatcher can assign it. Planned
  minutes are the caller's estimate, or five minutes per reserved
  allocation stop with a fifteen-minute floor.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.errors import (
    ConflictError,
    NotFoundError,
    StateError,
)
from frostline.orders_common import _order_row
from frostline.timeutil import now_ts
from frostline.validation import optional_text
from frostline.waves_common import (
    MEMBER_STATUSES,
    WAVE_STATUSES,
    _member_units,
    _sync_wave,
    _wave_row,
    audit_wave,
    require_str,
)
from frostline.waves_picking import cancel_wave, complete_wave, pick, pick_list, short_pick
from frostline.waves_release import MIN_TASK_MINUTES, MINUTES_PER_STOP, release_wave
from frostline.waves_schema import require_waves_schema

__all__ = [
    "MEMBER_STATUSES",
    "MINUTES_PER_STOP",
    "MIN_TASK_MINUTES",
    "WAVE_STATUSES",
    "add_order",
    "cancel_wave",
    "complete_wave",
    "create_wave",
    "get_wave",
    "list_waves",
    "pick",
    "pick_list",
    "release_wave",
    "remove_order",
    "short_pick",
]


def add_order(
    conn: sqlite3.Connection, number: str, reference: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Add a draft or confirmed order to a planned wave."""
    require_waves_schema(conn)
    require_str(reference, field="order reference")
    with db.transaction(conn):
        wave = _wave_row(conn, number)
        if wave["status"] != "planned":
            raise StateError(
                f"wave {wave['number']} is {wave['status']}; orders join while planned"
            )
        order = _order_row(conn, reference)
        if order["status"] not in ("draft", "confirmed"):
            raise StateError(
                f"order {order['reference']} is {order['status']}; "
                "only draft or confirmed orders join a wave"
            )
        holding = conn.execute(
            "SELECT w.number FROM wave_orders wo "
            "JOIN picking_waves w ON w.id = wo.wave_id "
            "WHERE wo.order_id = ? AND wo.status IN ('pending', 'reserved', 'failed', 'picking')",
            (order["id"],),
        ).fetchone()
        if holding is not None:
            raise ConflictError(
                f"order {order['reference']} is already in open wave {holding['number']}"
            )
        existing = conn.execute(
            "SELECT id, status FROM wave_orders WHERE wave_id = ? AND order_id = ?",
            (wave["id"], order["id"]),
        ).fetchone()
        if existing is None:
            conn.execute(
                "INSERT INTO wave_orders (wave_id, order_id, added_at) VALUES (?, ?, ?)",
                (wave["id"], order["id"], now_ts()),
            )
        else:
            # Previously removed from this same wave: rejoin as pending.
            conn.execute(
                "UPDATE wave_orders SET status = 'pending', failure_reason = '', "
                "added_at = ?, removed_at = '', remove_reason = '' WHERE id = ?",
                (now_ts(), existing["id"]),
            )
        audit_wave(
            conn,
            actor,
            "add_order",
            wave["number"],
            {"order": order["reference"], "order_status": order["status"]},
        )
    return get_wave(conn, str(wave["number"]))


def remove_order(
    conn: sqlite3.Connection,
    number: str,
    reference: str,
    *,
    reason: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Take an order out of a wave without touching the order itself.

    Reservations stay exactly as they are; the order can be picked
    on its own or join another wave. An order with units already
    picked in this wave cannot leave mid-walk.
    """
    require_waves_schema(conn)
    clean_reason = optional_text(
        require_str(reason, field="reason") if reason is not None else None, field="reason"
    )
    require_str(reference, field="order reference")
    with db.transaction(conn):
        wave = _wave_row(conn, number)
        if wave["status"] in ("completed", "cancelled"):
            raise StateError(f"wave {wave['number']} is {wave['status']}; it is closed")
        order = _order_row(conn, reference)
        member = conn.execute(
            "SELECT * FROM wave_orders WHERE wave_id = ? AND order_id = ?",
            (wave["id"], order["id"]),
        ).fetchone()
        if member is None or member["status"] == "removed":
            raise NotFoundError("wave order", f"{wave['number']}/{order['reference']}")
        if member["status"] == "done":
            raise StateError(
                f"order {order['reference']} is done in wave {wave['number']}; "
                "finished work cannot be removed"
            )
        if _member_units(conn, int(order["id"]))["qty_picked"] > 0:
            raise StateError(
                f"order {order['reference']} already has picked units in wave "
                f"{wave['number']}; finish or short-close it instead"
            )
        conn.execute(
            "UPDATE wave_orders SET status = 'removed', removed_at = ?, "
            "remove_reason = ? WHERE id = ?",
            (now_ts(), clean_reason, member["id"]),
        )
        audit_wave(
            conn,
            actor,
            "remove_order",
            wave["number"],
            {"order": order["reference"], "reason": clean_reason},
        )
        _sync_wave(conn, wave, actor=actor)
    return get_wave(conn, str(wave["number"]))


# Planning and reads are implemented in waves_planning and re-exported
# here; the import sits at the bottom, mirroring waves_picking above.
from frostline.waves_planning import (  # noqa: E402
    _next_number,  # noqa: F401
    create_wave,
    get_wave,
    list_waves,
)
