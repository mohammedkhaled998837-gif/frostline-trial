"""Lot listing, detail, and the guarded status lifecycle.

Split from :mod:`frostline.inventory_lots` (which owns lot
registration and lookup) so each module stays reviewable. A lot's
status gates what the rest of the warehouse may do with it: only
available lots can be reserved or picked, quarantined lots can still
receive stock for isolation, and damaged or expired lots can never
quietly become available again.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import db as db_module
from frostline.errors import StateError
from frostline.inventory_common import (
    LOT_STATUSES,
    customer_row,
    lot_dict,
    lot_row,
    record_lot_audit,
)
from frostline.timeutil import add_days, today_utc
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_pagination,
    status_search_clauses,
    where_clause,
)

# Guarded lot status transitions. Damaged and expired lots never return
# to available: once product integrity is in doubt, the only ways out
# are quarantine for investigation or depletion once the units are gone.
_LOT_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "available": ("quarantine", "damaged", "expired", "depleted"),
    "quarantine": ("available", "damaged", "expired", "depleted"),
    "damaged": ("quarantine", "depleted"),
    "expired": ("quarantine", "depleted"),
    "depleted": ("available", "quarantine"),
}


def list_lots(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    sku: str | None = None,
    status: str | None = None,
    expiring_within_days: int | None = None,
    expired_only: bool = False,
    today: date | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List lots, earliest expiry first, with optional filters.

    ``expiring_within_days`` keeps lots whose expiry falls between
    today and today plus that many days; ``expired_only`` keeps lots
    whose expiry date has already passed. Undated lots match neither.
    """
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if customer_code is not None:
        clauses.append("p.customer_id = ?")
        params.append(customer_row(conn, customer_code)["id"])
    if sku is not None:
        clauses.append("p.sku = ?")
        params.append(require_code(sku, field="sku"))
    status_clauses, status_params = status_search_clauses(
        status=status,
        choices=LOT_STATUSES,
        field="lot status",
        search=None,
        search_columns=(),
        status_column="l.status",
    )
    clauses.extend(status_clauses)
    params.extend(status_params)
    reference_day = today or today_utc()
    if expired_only:
        clauses.append("l.expiry_date != '' AND l.expiry_date < ?")
        params.append(reference_day.isoformat())
    if expiring_within_days is not None:
        require_non_negative_int(expiring_within_days, field="expiring within days")
        clauses.append("l.expiry_date >= ? AND l.expiry_date <= ?")
        params.append(reference_day.isoformat())
        params.append(add_days(reference_day, expiring_within_days).isoformat())
    where = where_clause(clauses)
    rows = conn.execute(
        "SELECT l.* FROM lots l JOIN products p ON p.id = l.product_id "  # noqa: S608
        f"{where} ORDER BY (l.expiry_date = ''), l.expiry_date, l.id "
        "LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return [lot_dict(conn, row) for row in rows]


def lot_detail(conn: sqlite3.Connection, *, lot_id: int) -> dict[str, Any]:
    """A lot plus its stock position at every location holding it."""
    result = lot_dict(conn, lot_row(conn, lot_id))
    rows = conn.execute(
        "SELECT s.location_id, loc.code AS location_code, ch.code AS chamber_code, "
        "s.qty_units, s.reserved_units, "
        "(s.qty_units - s.reserved_units) AS available_units "
        "FROM stock s JOIN locations loc ON loc.id = s.location_id "
        "JOIN chambers ch ON ch.id = loc.chamber_id "
        "WHERE s.lot_id = ? ORDER BY loc.code",
        (lot_id,),
    ).fetchall()
    result["locations"] = [dict(row) for row in rows]
    return result


def _require_releasable(conn: sqlite3.Connection, lot: sqlite3.Row) -> None:
    """Block every path that would quietly resurrect a suspect lot.

    Direct damaged/expired -> available is already refused by the
    transition table, but damaged -> quarantine -> available walked
    around it, and the generic status change also bypassed the open
    damage-event guard that release_quarantine enforces.
    """
    if lot["expiry_date"] and str(lot["expiry_date"]) < today_utc().isoformat():
        raise StateError(
            f"lot {lot['lot_code']} expired on {lot['expiry_date']}; "
            "expired lots cannot return to available"
        )
    open_damage = conn.execute(
        "SELECT COUNT(*) FROM damage_events WHERE lot_id = ? AND status = 'open'",
        (int(lot["id"]),),
    ).fetchone()[0]
    if open_damage:
        raise StateError(
            f"lot {lot['lot_code']} has {open_damage} open damage event(s); "
            "resolve them and release quarantine through the damage workflow"
        )
    condemned = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity = 'lot' AND entity_id = ? "
        "AND ((action = 'lot.status' "
        'AND (detail LIKE \'%"to":"damaged"%\' OR detail LIKE \'%"to":"expired"%\')) '
        "OR action = 'expiry.sweep')",
        (str(int(lot["id"])),),
    ).fetchone()[0]
    if condemned:
        raise StateError(
            f"lot {lot['lot_code']} was previously marked damaged or expired; "
            "such lots never return to available"
        )


def set_lot_status(
    conn: sqlite3.Connection,
    *,
    lot_id: int,
    status: str,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Move a lot through its guarded status transitions.

    A lot can only become depleted once no units remain anywhere, and
    a lot with reserved units cannot leave available/quarantine until
    those reservations are released or shipped.
    """
    lot = lot_row(conn, lot_id)
    new_status = require_choice(status, LOT_STATUSES, field="lot status")
    current = str(lot["status"])
    if new_status == current:
        raise StateError(f"lot {lot['lot_code']} is already {current}")
    if new_status not in _LOT_TRANSITIONS[current]:
        allowed = ", ".join(_LOT_TRANSITIONS[current])
        raise StateError(
            f"lot {lot['lot_code']} cannot move from {current} to {new_status}; "
            f"allowed transitions: {allowed}"
        )
    totals = lot_dict(conn, lot)
    if new_status == "depleted" and totals["on_hand_units"] > 0:
        raise StateError(
            f"lot {lot['lot_code']} still holds {totals['on_hand_units']} units; "
            "ship, dispose, or adjust them away before marking it depleted"
        )
    if new_status != "available" and totals["reserved_units"] > 0:
        raise StateError(
            f"lot {lot['lot_code']} has {totals['reserved_units']} reserved units; "
            "release or ship them before changing its status"
        )
    if new_status == "available":
        _require_releasable(conn, lot)
    clean_reason = optional_text(reason, field="reason")
    with db_module.transaction(conn):
        conn.execute("UPDATE lots SET status = ? WHERE id = ?", (new_status, lot_id))
        record_lot_audit(
            conn,
            actor,
            "lot.status",
            lot_id,
            {
                "lot_code": lot["lot_code"],
                "from": current,
                "to": new_status,
                "reason": clean_reason,
            },
        )
    return lot_dict(conn, lot_row(conn, lot_id))


__all__ = [
    "list_lots",
    "lot_detail",
    "set_lot_status",
]
