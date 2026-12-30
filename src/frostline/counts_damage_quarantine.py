"""Quarantine placement and release handling.

Split from :mod:`frostline.counts_damage` at the quarantine seam;
the public name is re-exported there so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.counts_common import (
    audit_lot,
    check_capacity,
    find_quarantine_location,
    lot_label,
    move_units,
    refresh_lot_status,
    require_open_damage_free,
    resolve_location,
    resolve_lot,
)
from frostline.errors import CapacityError, StateError, ValidationError
from frostline.inventory_common import (
    ensure_location_writable,
    ensure_temperature_compatible,
    location_row,
)
from frostline.validation import require_text


def _quarantine_target(
    conn: sqlite3.Connection,
    source: sqlite3.Row,
    qty: int,
    quarantine_location_code: str | None,
) -> sqlite3.Row:
    if quarantine_location_code is not None:
        target = resolve_location(conn, quarantine_location_code)
        if str(target["kind"]) != "quarantine":
            raise ValidationError(
                f"location {target['code']} is a {target['kind']} location, "
                "not a quarantine location"
            )
        if str(target["status"]) != "active":
            raise StateError(f"quarantine location {target['code']} is {target['status']}")
        if int(target["id"]) != int(source["id"]):
            check_capacity(conn, target, qty)
        return target
    if str(source["kind"]) == "quarantine":
        return source
    found = find_quarantine_location(conn, chamber_id=int(source["chamber_id"]), qty=qty)
    if found is None:
        exists = conn.execute(
            "SELECT COUNT(*) AS n FROM locations WHERE chamber_id = ? "
            "AND kind = 'quarantine' AND status = 'active'",
            (int(source["chamber_id"]),),
        ).fetchone()
        if int(exists["n"]) > 0:
            raise CapacityError(
                f"quarantine locations in the chamber of {source['code']} have no room "
                f"for {qty} more units; free space or pass quarantine_location_code"
            )
        raise StateError(
            f"no active quarantine location in the chamber of {source['code']}; "
            "create one or pass quarantine_location_code"
        )
    return found


def release_quarantine(
    conn: sqlite3.Connection,
    *,
    lot_reference: str | int,
    reason: str,
    to_location_code: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Return a quarantined lot to available stock.

    Requires no open damage events for the lot. With
    ``to_location_code`` every unit sitting in a quarantine location
    moves there; without it the units stay where they are and only
    the lot status changes, for operators who will move them as part
    of a separate putaway.
    """
    clean_reason = require_text(reason, field="reason", max_length=500)
    lot = resolve_lot(conn, lot_reference)
    if str(lot["status"]) != "quarantine":
        raise StateError(
            f"lot {lot_label(lot)} is {lot['status']}, not quarantine; nothing to release"
        )
    require_open_damage_free(conn, int(lot["id"]), "release quarantine")
    quarantined = conn.execute(
        "SELECT stock.*, locations.code AS location_code FROM stock "
        "JOIN locations ON locations.id = stock.location_id "
        "WHERE stock.lot_id = ? AND locations.kind = 'quarantine' "
        "AND stock.qty_units > 0 ORDER BY locations.code",
        (int(lot["id"]),),
    ).fetchall()
    target: sqlite3.Row | None = None
    if to_location_code is not None:
        target = resolve_location(conn, to_location_code)
        if str(target["kind"]) == "quarantine":
            raise ValidationError(
                f"release target {target['code']} is itself a quarantine location"
            )
        if str(target["status"]) != "active":
            raise StateError(f"release target {target['code']} is {target['status']}")
        # The release move is a putaway: the target chamber must be
        # active and temperature-compatible with the lot, exactly as
        # receiving and inventory moves already require.
        enriched_target = location_row(conn, str(target["code"]))
        ensure_location_writable(enriched_target)
        ensure_temperature_compatible(conn, lot, enriched_target)
        total = sum(int(row["qty_units"]) for row in quarantined)
        check_capacity(conn, target, total)
    moved = 0
    with db.transaction(conn):
        if target is not None:
            for row in quarantined:
                source = resolve_location(conn, str(row["location_code"]))
                qty = int(row["qty_units"]) - int(row["reserved_units"])
                if qty <= 0:
                    continue
                move_units(
                    conn,
                    lot=lot,
                    source=source,
                    target=target,
                    qty=qty,
                    kind="move",
                    reference="quarantine-release",
                    actor=actor,
                    note=f"released from quarantine: {clean_reason}",
                )
                moved += qty
        conn.execute("UPDATE lots SET status = 'available' WHERE id = ?", (int(lot["id"]),))
        # Reserved units left behind in quarantine keep the summary
        # honest: recompute rather than trusting the forced value.
        new_status = refresh_lot_status(conn, int(lot["id"]))
        audit_lot(
            conn,
            actor=actor,
            action="quarantine.release",
            lot=lot,
            detail={
                "reason": clean_reason,
                "moved_units": moved,
                "to_location": target["code"] if target is not None else "",
                "lot_status": new_status,
            },
        )
    return {
        "lot_id": int(lot["id"]),
        "lot": lot_label(lot),
        "lot_status": new_status,
        "moved_units": moved,
        "to_location_code": target["code"] if target is not None else "",
        "reason": clean_reason,
    }
