"""Yard stay appointment links and reefer checks (split from yard)."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import DatabaseError, StateError, ValidationError
from frostline.validation import actor_name, format_temp, optional_text, require_temp_milli
from frostline.yard import _last_event_at, _moment, _parked_or_raise
from frostline.yard_registry import _audit, _resolve_appointment
from frostline.yard_reports import is_reefer, parked_stay_row, spot_row, stay_dict
from frostline.yard_schema import require_yard_schema

Record = dict[str, Any]


def link_appointment(
    conn: sqlite3.Connection,
    plate: str,
    appointment_number: str | None,
    *,
    actor: str | None = None,
) -> Record:
    """Link a parked stay to a dock appointment, or unlink with None."""
    require_yard_schema(conn)
    with db_module.transaction(conn):
        vehicle, stay = _parked_or_raise(conn, plate)
        appointment_id: int | None = None
        number = ""
        if appointment_number is not None:
            appointment = _resolve_appointment(
                conn, vehicle, appointment_number, spot_row(conn, str(stay["spot_code"]))
            )
            appointment_id = int(appointment["id"])
            number = str(appointment["number"])
        conn.execute(
            "UPDATE yard_stays SET appointment_id = ? WHERE id = ?",
            (appointment_id, int(stay["id"])),
        )
        _audit(
            conn,
            actor,
            "yard.link_appointment",
            "yard_vehicle",
            str(vehicle["plate"]),
            {"from": stay["appointment_number"] or "", "to": number},
        )
        linked = parked_stay_row(conn, int(vehicle["id"]))
        if linked is None:
            raise DatabaseError("yard stay vanished after appointment link")
        return stay_dict(linked)


def record_temp_check(
    conn: sqlite3.Connection,
    plate: str,
    *,
    temp_milli: int,
    at: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record a reefer temperature check against the parked stay.

    The setpoint and tolerance are snapshotted onto the check; a
    reading further than the tolerance from the setpoint (either
    direction: a frozen chilled load is as lost as a warm frozen
    one) is flagged as an excursion.
    """
    require_yard_schema(conn)
    temp = require_temp_milli(temp_milli, field="temperature")
    moment = _moment(at, field="check time")
    cleaned_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        vehicle, stay = _parked_or_raise(conn, plate)
        if not is_reefer(str(vehicle["kind"])):
            raise StateError(
                f"yard vehicle {vehicle['plate']} is not a reefer; temperature checks do not apply"
            )
        last = _last_event_at(conn, int(stay["id"]), str(stay["checked_in_at"]))
        if moment < last:
            raise ValidationError(
                f"check time {moment} is before this stay's previous event at {last}"
            )
        setpoint = int(vehicle["reefer_setpoint_milli"])
        tolerance = int(vehicle["tolerance_milli"])
        deviation = temp - setpoint
        excursion = abs(deviation) > tolerance
        cursor = conn.execute(
            "INSERT INTO yard_temp_checks (vehicle_id, stay_id, spot_id, checked_at, "
            "temp_milli, setpoint_milli, tolerance_milli, deviation_milli, excursion, "
            "actor, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(vehicle["id"]),
                int(stay["id"]),
                int(stay["spot_id"]),
                moment,
                temp,
                setpoint,
                tolerance,
                deviation,
                int(excursion),
                actor_name(actor),
                cleaned_note,
            ),
        )
        _audit(
            conn,
            actor,
            "yard.temp_check",
            "yard_vehicle",
            str(vehicle["plate"]),
            {
                "temp_milli": temp,
                "setpoint_milli": setpoint,
                "deviation_milli": deviation,
                "excursion": excursion,
                "at": moment,
            },
        )
        return {
            "id": int(cursor.lastrowid or 0),
            "plate": vehicle["plate"],
            "spot_code": stay["spot_code"],
            "plugged": stay["spot_kind"] == "reefer_plug",
            "checked_at": moment,
            "temp_milli": temp,
            "temp": format_temp(temp),
            "setpoint_milli": setpoint,
            "setpoint": format_temp(setpoint),
            "tolerance_milli": tolerance,
            "deviation_milli": deviation,
            "excursion": excursion,
            "note": cleaned_note,
        }
