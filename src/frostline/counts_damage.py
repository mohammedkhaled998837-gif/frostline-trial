"""Damage events and quarantine handling.

Reporting damage always does two things: it records an event a person
must eventually resolve, and it immediately makes the affected units
unavailable for picking. How they become unavailable depends on the
disposition:

* ``quarantine`` physically moves the units into a quarantine-kind
  location (named explicitly, or the best one in the same chamber),
  where picking logic that respects location kind cannot reach them.
* ``dispose`` and ``return`` remove the units from stock at once,
  with a negative movement; the open event remains as the paperwork
  trail for the write-off or the customer claim.

Only unreserved units can be reported damaged. If the damaged cases
were promised to an order, the order must be shorted deliberately
(release the reservation) rather than silently by a damage report.

Releasing quarantine is the mirror image: the lot must have no open
damage events, and the operator gives a reason. Units can be moved
back to a working location in the same step.

Reporting damage lives here; event queries and resolution live in
``counts_damage_events`` and are re-exported below.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.counts_common import (
    adjust_stock_qty,
    audit_lot,
    available_units,
    lot_label,
    move_units,
    record_movement,
    refresh_lot_status,
    resolve_location,
    resolve_lot,
)
from frostline.counts_damage_reports import damage_summary, quarantined_stock
from frostline.errors import DatabaseError, InsufficientStockError, StateError
from frostline.timeutil import now_ts
from frostline.validation import (
    actor_name,
    require_choice,
    require_positive_int,
    require_text,
)

__all__ = [
    "DAMAGE_STATUSES",
    "DISPOSITIONS",
    "damage_summary",
    "get_damage_event",
    "list_damage_events",
    "quarantined_stock",
    "release_quarantine",
    "report_damage",
    "resolve_damage_event",
]


def report_damage(
    conn: sqlite3.Connection,
    *,
    lot_reference: str | int,
    location_code: str,
    qty: int,
    reason: str,
    disposition: str = "quarantine",
    quarantine_location_code: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Report damaged units and make them unavailable immediately."""
    require_positive_int(qty, field="qty")
    clean_reason = require_text(reason, field="reason", max_length=500)
    clean_disposition = require_choice(disposition, DISPOSITIONS, field="disposition")
    lot = resolve_lot(conn, lot_reference)
    location = resolve_location(conn, location_code)
    if str(lot["status"]) in ("expired", "depleted"):
        raise StateError(
            f"lot {lot_label(lot)} is {lot['status']}; damage reporting no longer applies"
        )
    available = available_units(conn, lot_id=int(lot["id"]), location_id=int(location["id"]))
    if qty > available:
        raise InsufficientStockError(
            f"{lot_label(lot)} at {location['code']} (unreserved)", qty, available
        )
    target: sqlite3.Row | None = None
    if clean_disposition == "quarantine":
        target = _quarantine_target(conn, location, qty, quarantine_location_code)
    with db.transaction(conn):
        cursor = conn.execute(
            "INSERT INTO damage_events (lot_id, location_id, qty_units, reason, "
            "disposition, status, reported_by, reported_at) "
            "VALUES (?, ?, ?, ?, ?, 'open', ?, ?)",
            (
                int(lot["id"]),
                int(location["id"]),
                qty,
                clean_reason,
                clean_disposition,
                actor_name(actor),
                now_ts(),
            ),
        )
        event_id = int(cursor.lastrowid or 0)
        reference = f"damage:{event_id}"
        if clean_disposition == "quarantine":
            # target is always set above for the quarantine disposition.
            if target is None:
                raise DatabaseError("quarantine damage target vanished")
            if int(target["id"]) == int(location["id"]):
                # Units stay put, so the ledger pair nets to zero while
                # still recording the damage event in movement history.
                for signed_qty in (-qty, qty):
                    record_movement(
                        conn,
                        kind="damage",
                        lot_id=int(lot["id"]),
                        qty_units=signed_qty,
                        from_location_id=int(location["id"]),
                        to_location_id=int(location["id"]),
                        reference=reference,
                        actor=actor,
                        note=f"damaged in place in quarantine: {clean_reason}",
                    )
            else:
                move_units(
                    conn,
                    lot=lot,
                    source=location,
                    target=target,
                    qty=qty,
                    kind="damage",
                    reference=reference,
                    actor=actor,
                    note=f"damaged, moved to quarantine: {clean_reason}",
                )
        else:
            adjust_stock_qty(
                conn, lot_id=int(lot["id"]), location_id=int(location["id"]), delta=-qty
            )
            record_movement(
                conn,
                kind=clean_disposition,
                lot_id=int(lot["id"]),
                qty_units=-qty,
                from_location_id=int(location["id"]),
                to_location_id=None,
                reference=reference,
                actor=actor,
                note=f"damaged, {clean_disposition}: {clean_reason}",
            )
        new_status = refresh_lot_status(conn, int(lot["id"]))
        audit_lot(
            conn,
            actor=actor,
            action="damage.report",
            lot=lot,
            detail={
                "event_id": event_id,
                "location": location["code"],
                "qty": qty,
                "disposition": clean_disposition,
                "quarantine_location": target["code"] if target is not None else "",
                "lot_status": new_status,
            },
        )
    result = get_damage_event(conn, event_id)
    result["quarantine_location_code"] = target["code"] if target is not None else ""
    result["lot_status"] = new_status
    return result


# Event records (vocabulary, queries, resolution) live in
# counts_damage_events and quarantine placement/release in
# counts_damage_quarantine (split for size); re-exported here so
# callers see one damage module.
from frostline.counts_damage_events import (  # noqa: E402
    _EVENT_SELECT,  # noqa: F401
    DAMAGE_STATUSES,
    DISPOSITIONS,
    _audit_damage,  # noqa: F401
    _event_dict,  # noqa: F401
    get_damage_event,
    list_damage_events,
    resolve_damage_event,
)
from frostline.counts_damage_quarantine import (  # noqa: E402
    _quarantine_target,
    release_quarantine,
)
