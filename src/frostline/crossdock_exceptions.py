"""Cross-dock diversion, exception holds, and cancellation.

Split from :mod:`frostline.crossdock_dispatch` at the point where a
staged flow leaves the happy path: unallocated units divert into
ordinary storage, open flows go on exception hold and come back off
it, and an unstaged planned flow cancels. The dispatch module
re-exports these so callers have one import point.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.crossdock_reports import (
    EXCEPTION_KINDS,
    OPEN_FLOW_STATUSES,
    flow_row,
    get_flow,
)
from frostline.crossdock_schema import require_crossdock_schema
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.inventory import move_stock
from frostline.inventory_common import location_row
from frostline.receiving_core import GOOD_LOCATION_KINDS
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_positive_int,
    require_text,
)

_audit = audit.entity_recorder("crossdock_flow", "crossdock")


def divert_flow(
    conn: sqlite3.Connection,
    *,
    number: str,
    location_code: str,
    qty: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Move unallocated staged units into ordinary storage.

    The escape hatch when the outbound truck is not coming: units
    become regular stock (FEFO-visible) at a pallet/shelf/bulk
    location. Reserved units are never diverted from under an order.
    """
    require_crossdock_schema(conn)
    with db.transaction(conn):
        flow = flow_row(conn, number)
        if flow["status"] not in ("staged", "exception"):
            raise StateError(f"flow {flow['number']} is {flow['status']} and cannot divert")
        unallocated = (
            int(flow["staged_qty"]) - int(flow["allocated_qty"]) - int(flow["diverted_qty"])
        )
        if unallocated <= 0:
            raise StateError(f"flow {flow['number']} has no unallocated staged units")
        amount = unallocated if qty is None else require_positive_int(qty, field="qty")
        if amount > unallocated:
            raise ConflictError(
                f"flow {flow['number']} has {unallocated} unallocated staged units; "
                f"cannot divert {amount}"
            )
        destination = location_row(conn, location_code)
        if destination["kind"] not in GOOD_LOCATION_KINDS:
            raise ValidationError(
                f"diverted units need a pallet, shelf, or bulk location; "
                f"{destination['code']} is a {destination['kind']} location"
            )
        move_stock(
            conn,
            lot_id=int(flow["lot_id"]),
            from_location_code=str(flow["lane_code"]),
            to_location_code=str(destination["code"]),
            qty=amount,
            reference=str(flow["number"]),
            note=f"Cross-dock flow {flow['number']} diverted to storage",
            actor=actor,
        )
        diverted = int(flow["diverted_qty"]) + amount
        remaining = int(flow["staged_qty"]) - int(flow["dispatched_qty"]) - diverted
        counted = int(flow["staged_qty"]) + int(flow["damaged_qty"])
        complete = remaining <= 0 and (
            counted >= int(flow["expected_qty"]) or flow["receipt_status"] == "completed"
        )
        status = str(flow["status"])
        if complete:
            status = "dispatched" if int(flow["dispatched_qty"]) > 0 else "diverted"
        conn.execute(
            "UPDATE crossdock_flows SET diverted_qty = ?, status = ?, "
            "closed_at = CASE WHEN ? THEN ? ELSE closed_at END WHERE id = ?",
            (diverted, status, 1 if complete else 0, now_ts(), int(flow["id"])),
        )
        _audit(
            conn,
            actor,
            "divert",
            str(flow["number"]),
            {"qty": amount, "location": str(destination["code"])},
        )
    result = get_flow(conn, number)
    result["diverted_now"] = amount
    return result


def report_exception(
    conn: sqlite3.Connection,
    *,
    number: str,
    kind: str,
    note: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Put an open flow on exception hold (short, damaged, other)."""
    require_crossdock_schema(conn)
    clean_kind = require_choice(kind, EXCEPTION_KINDS, field="kind")
    clean_note = require_text(note, field="note")
    with db.transaction(conn):
        flow = flow_row(conn, number)
        if flow["status"] not in OPEN_FLOW_STATUSES:
            raise StateError(f"flow {flow['number']} is {flow['status']}; no exception to raise")
        if (
            flow["status"] == "exception"
            and flow["exception_kind"] in ("damaged", "other")
            and clean_kind == "short"
        ):
            raise StateError(
                f"flow {flow['number']} is on {flow['exception_kind']} exception "
                "hold; it cannot be downgraded to a short exception -- "
                "resolve it explicitly first"
            )
        conn.execute(
            "UPDATE crossdock_flows SET status = 'exception', exception_kind = ?, "
            "exception_note = ? WHERE id = ?",
            (clean_kind, clean_note, int(flow["id"])),
        )
        _audit(
            conn,
            actor,
            "exception",
            str(flow["number"]),
            {"kind": clean_kind, "note": clean_note},
        )
    return get_flow(conn, number)


def resolve_exception(
    conn: sqlite3.Connection,
    *,
    number: str,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Clear an exception hold, returning the flow to staged/planned."""
    require_crossdock_schema(conn)
    with db.transaction(conn):
        flow = flow_row(conn, number)
        if flow["status"] != "exception":
            raise StateError(f"flow {flow['number']} is {flow['status']}; no exception to resolve")
        status = "staged" if int(flow["staged_qty"]) > 0 else "planned"
        conn.execute(
            "UPDATE crossdock_flows SET status = ?, exception_kind = '', "
            "exception_note = ? WHERE id = ?",
            (status, optional_text(note, field="note"), int(flow["id"])),
        )
        _audit(
            conn,
            actor,
            "resolve_exception",
            str(flow["number"]),
            {"note": optional_text(note, field="note")},
        )
    return get_flow(conn, number)


def cancel_flow(
    conn: sqlite3.Connection,
    *,
    number: str,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Cancel a planned flow before any units are staged."""
    require_crossdock_schema(conn)
    clean_reason = optional_text(reason, field="reason")
    with db.transaction(conn):
        flow = flow_row(conn, number)
        if (
            flow["status"] != "planned"
            or int(flow["staged_qty"]) > 0
            or int(flow["damaged_qty"]) > 0
        ):
            raise StateError(
                f"flow {flow['number']} is {flow['status']} with "
                f"{flow['staged_qty']} staged and {flow['damaged_qty']} damaged "
                "units; only an unstaged planned flow with nothing counted "
                "can cancel -- dispatch or divert what is in the lane"
            )
        conn.execute(
            "UPDATE crossdock_flows SET status = 'cancelled', closed_at = ?, "
            "note = CASE WHEN ? <> '' THEN ? ELSE note END WHERE id = ?",
            (now_ts(), clean_reason, clean_reason, int(flow["id"])),
        )
        _audit(conn, actor, "cancel", str(flow["number"]), {"reason": clean_reason})
    return get_flow(conn, number)
