"""Cross-dock dispatch: picking allocated staging units out.

Split from :mod:`frostline.crossdock_dispatch`, which keeps
allocation and re-exports ``dispatch_flow`` so existing imports
keep working. Dispatch picks through the ordinary order path.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.crossdock_report_lookups import flow_row
from frostline.crossdock_reports import get_flow
from frostline.crossdock_schema import require_crossdock_schema
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.orders_fulfilment import pick_allocation
from frostline.timeutil import now_ts, require_not_future
from frostline.validation import require_positive_int

_audit = audit.entity_recorder("crossdock_flow", "crossdock")


def dispatch_flow(
    conn: sqlite3.Connection,
    *,
    number: str,
    qty: int | None = None,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Pick allocated staging units out of the lane for dispatch.

    Picks through the ordinary order path, so stock, movements, and
    order progress stay consistent. An unresolved damaged/other
    exception holds dispatch; a short exception does not -- what
    arrived may still ship.
    """
    require_crossdock_schema(conn)
    if at is not None and not isinstance(at, str):
        raise ValidationError("at must be an ISO timestamp")
    dispatched_at = require_not_future(at, field="at") if at is not None else now_ts()
    with db.transaction(conn):
        flow = flow_row(conn, number)
        if flow["status"] not in ("staged", "exception"):
            raise StateError(f"flow {flow['number']} is {flow['status']} and cannot dispatch")
        if flow["status"] == "exception" and flow["exception_kind"] != "short":
            raise StateError(
                f"flow {flow['number']} is on {flow['exception_kind']} exception hold; "
                "resolve it before dispatching"
            )
        if flow["staged_at"] and dispatched_at < str(flow["staged_at"]):
            raise ValidationError("dispatch time must not be before the staging time")
        links = conn.execute(
            "SELECT fa.allocation_id, a.qty_units, o.reference AS order_reference "
            "FROM crossdock_flow_allocations fa "
            "JOIN allocations a ON a.id = fa.allocation_id "
            "JOIN orders o ON o.id = fa.order_id "
            "WHERE fa.flow_id = ? AND a.status = 'reserved' ORDER BY fa.id",
            (int(flow["id"]),),
        ).fetchall()
        reserved = sum(int(link["qty_units"]) for link in links)
        if reserved <= 0:
            raise StateError(f"flow {flow['number']} has no reserved units to dispatch")
        amount = reserved if qty is None else require_positive_int(qty, field="qty")
        if amount > reserved:
            raise ConflictError(
                f"flow {flow['number']} has {reserved} reserved units; cannot dispatch {amount}"
            )
        remaining = amount
        for link in links:
            if remaining <= 0:
                break
            take = min(remaining, int(link["qty_units"]))
            pick_allocation(
                conn,
                str(link["order_reference"]),
                allocation_id=int(link["allocation_id"]),
                qty=take,
                actor=actor,
            )
            remaining -= take
        dispatched = int(flow["dispatched_qty"]) + amount
        staged = int(flow["staged_qty"])
        diverted = int(flow["diverted_qty"])
        counted = staged + int(flow["damaged_qty"])
        complete = dispatched + diverted >= staged and (
            counted >= int(flow["expected_qty"]) or flow["receipt_status"] == "completed"
        )
        status = "dispatched" if complete and dispatched > 0 else str(flow["status"])
        conn.execute(
            "UPDATE crossdock_flows SET dispatched_qty = ?, status = ?, "
            "dispatched_at = ?, "
            "closed_at = CASE WHEN ? THEN ? ELSE closed_at END WHERE id = ?",
            (
                dispatched,
                status,
                dispatched_at,
                1 if complete else 0,
                dispatched_at,
                int(flow["id"]),
            ),
        )
        _audit(conn, actor, "dispatch", str(flow["number"]), {"qty": amount, "complete": complete})
    result = get_flow(conn, number)
    result["dispatched_now"] = amount
    return result
