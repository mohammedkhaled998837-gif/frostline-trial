"""Stay-link guards for yard check-ins.

Split out of :mod:`frostline.yard_registry` (spots and reefer
setpoint tuning), which re-exports these helpers so callers may
import them from either module. A check-in must not overlap a
departed stay in the record, and a stay linked to a dock
appointment must agree with that appointment on carrier and site.
"""

from __future__ import annotations

import sqlite3

from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)


def _table_present(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row is not None and int(row["n"]) > 0


def _appointment_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    if not _table_present(conn, "dock_appointments"):
        raise DatabaseError("dock tables are missing; appointments cannot be resolved")
    if not isinstance(number, str) or not number.strip():
        raise ValidationError(f"appointment number must be text, got {number!r}")
    cleaned = number.strip().upper()
    row = conn.execute("SELECT * FROM dock_appointments WHERE number = ?", (cleaned,)).fetchone()
    if row is None:
        raise NotFoundError("dock appointment", cleaned)
    return row  # type: ignore[no-any-return]


def _guard_no_historical_overlap(
    conn: sqlite3.Connection, vehicle: sqlite3.Row, spot: sqlite3.Row, moment: str
) -> None:
    """Refuse a backdated check-in overlapping a departed stay.

    The new stay is open-ended (the vehicle is parked now), so any
    start before the vehicle's or the spot's last check-out puts
    one of them in two places at once in the record. Adjacency at
    the check-out instant is clean.
    """
    row = conn.execute(
        "SELECT MAX(checked_out_at) AS last FROM yard_stays "
        "WHERE status = 'departed' AND (vehicle_id = ? OR spot_id = ?)",
        (int(vehicle["id"]), int(spot["id"])),
    ).fetchone()
    last_out = str(row["last"] or "") if row is not None else ""
    if last_out and moment < last_out:
        raise ConflictError(
            f"check-in at {moment} overlaps a departed stay of vehicle "
            f"{vehicle['plate']} or spot {spot['code']} that ended at {last_out}"
        )


def _resolve_appointment(
    conn: sqlite3.Connection,
    vehicle: sqlite3.Row,
    number: str,
    spot: sqlite3.Row | None = None,
) -> sqlite3.Row:
    appointment = _appointment_row(conn, number)
    if appointment["status"] in ("completed", "no_show", "cancelled"):
        raise StateError(
            f"dock appointment {appointment['number']} is {appointment['status']}; "
            "a parked vehicle cannot serve it"
        )
    if vehicle["carrier_id"] is not None and int(appointment["carrier_id"]) != int(
        vehicle["carrier_id"]
    ):
        raise ConflictError(
            f"dock appointment {appointment['number']} belongs to another carrier; "
            f"vehicle {vehicle['plate']} cannot serve it"
        )
    if spot is not None and spot["site_id"] is not None:
        door = conn.execute(
            "SELECT site_id FROM dock_doors WHERE id = ?", (int(appointment["door_id"]),)
        ).fetchone()
        if (
            door is not None
            and door["site_id"] is not None
            and int(door["site_id"]) != int(spot["site_id"])
        ):
            raise ConflictError(
                f"dock appointment {appointment['number']} is at another site; "
                f"vehicle {vehicle['plate']} parked on {spot['code']} cannot serve it"
            )
    return appointment
