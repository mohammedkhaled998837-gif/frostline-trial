"""Parked-stay moves and check-out (split from yard).

A vehicle under a roadworthiness hold cannot move or check out
until the hold is released, and container equipment under a
container hold cannot be handled either.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import DatabaseError, ValidationError
from frostline.validation import optional_text
from frostline.vehiclehold import refuse_if_vehicle_held
from frostline.yard import (
    _guard_spot_for,
    _last_event_at,
    _moment,
    _parked_or_raise,
    _record_move,
    _refuse_if_container_equipment_held,
)
from frostline.yard_registry import _audit
from frostline.yard_reports import spot_row, stay_dict
from frostline.yard_rows import parked_stay_row
from frostline.yard_schema import require_yard_schema

Record = dict[str, Any]


def move_vehicle(
    conn: sqlite3.Connection,
    plate: str,
    spot_code: str,
    *,
    at: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Move a parked vehicle to another spot."""
    require_yard_schema(conn)
    moment = _moment(at, field="move time")
    cleaned_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        vehicle, stay = _parked_or_raise(conn, plate)
        refuse_if_vehicle_held(conn, str(vehicle["plate"]))
        _refuse_if_container_equipment_held(conn, vehicle)
        spot = spot_row(conn, spot_code)
        if int(spot["id"]) == int(stay["spot_id"]):
            raise ValidationError(
                f"yard vehicle {vehicle['plate']} is already on spot {spot['code']}"
            )
        _guard_spot_for(spot, vehicle)
        last = _last_event_at(conn, int(stay["id"]), str(stay["checked_in_at"]))
        if moment < last:
            raise ValidationError(
                f"move time {moment} is before this stay's previous event at {last}"
            )
        conn.execute(
            "UPDATE yard_stays SET spot_id = ? WHERE id = ?",
            (int(spot["id"]), int(stay["id"])),
        )
        _record_move(
            conn,
            int(stay["id"]),
            int(vehicle["id"]),
            int(stay["spot_id"]),
            int(spot["id"]),
            "move",
            moment,
            actor,
            cleaned_note,
        )
        _audit(
            conn,
            actor,
            "yard.move",
            "yard_vehicle",
            str(vehicle["plate"]),
            {"from_spot": stay["spot_code"], "to_spot": spot["code"], "at": moment},
        )
        moved = parked_stay_row(conn, int(vehicle["id"]))
        if moved is None:
            raise DatabaseError(f"moved stay for {vehicle['plate']!r} vanished")
        return stay_dict(moved)


def check_out(
    conn: sqlite3.Connection,
    plate: str,
    *,
    at: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Check a parked vehicle out of the yard, closing its stay."""
    require_yard_schema(conn)
    moment = _moment(at, field="check-out time")
    cleaned_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        vehicle, stay = _parked_or_raise(conn, plate)
        refuse_if_vehicle_held(conn, str(vehicle["plate"]))
        _refuse_if_container_equipment_held(conn, vehicle)
        last = _last_event_at(conn, int(stay["id"]), str(stay["checked_in_at"]))
        if moment < last:
            raise ValidationError(
                f"check-out time {moment} is before this stay's previous event at {last}"
            )
        conn.execute(
            "UPDATE yard_stays SET status = 'departed', checked_out_at = ? WHERE id = ?",
            (moment, int(stay["id"])),
        )
        _record_move(
            conn,
            int(stay["id"]),
            int(vehicle["id"]),
            int(stay["spot_id"]),
            None,
            "check_out",
            moment,
            actor,
            cleaned_note,
        )
        _audit(
            conn,
            actor,
            "yard.check_out",
            "yard_vehicle",
            str(vehicle["plate"]),
            {"spot_code": stay["spot_code"], "at": moment, "checked_in_at": stay["checked_in_at"]},
        )
        row = conn.execute(
            "SELECT st.*, v.plate AS plate, v.kind AS vehicle_kind, "
            "c.code AS carrier_code, sp.code AS spot_code, sp.kind AS spot_kind, "
            "a.number AS appointment_number FROM yard_stays st "
            "JOIN yard_vehicles v ON v.id = st.vehicle_id "
            "LEFT JOIN dock_carriers c ON c.id = v.carrier_id "
            "JOIN yard_spots sp ON sp.id = st.spot_id "
            "LEFT JOIN dock_appointments a ON a.id = st.appointment_id "
            "WHERE st.id = ?",
            (int(stay["id"]),),
        ).fetchone()
        return stay_dict(row)
