"""Yard and vehicle management: stays, moves, and reefer checks.

The yard is where trailers and containers wait between the gate and
the dock. Registry (spots and vehicles) lives in
:mod:`frostline.yard_registry`; this module owns the stay lifecycle:

- check a vehicle in to a spot, move it between spots, check it out.
  One vehicle per spot and one spot per vehicle, checked inside the
  write transaction and backed by partial unique indexes. A
  reefer-plug spot only accepts reefer equipment; a reefer on a
  plain spot is parked unplugged and reported as such. A stay may
  link the dock appointment it serves, and the carrier must agree
  when both records name one.
- reefer temperature checks recorded against the parked stay with
  the setpoint and tolerance snapshotted, so a later setpoint change
  never rewrites whether a past reading was an excursion.

Every transition appends to the move ledger and the audit log inside
the same transaction. A vehicle under a roadworthiness hold cannot
check in, move, or check out until the hold is released, and
container equipment under a container hold cannot be handled
either: the cargo fence applies beside the roadworthiness one.
Timestamps may be backfilled (gate paperwork
arrives late) but never implausibly future, and a stay's clock only
moves forward: moves, checks, and check-out cannot precede the
previous event on the stay.

Presentation, listing, and reports live in
:mod:`frostline.yard_reports` and are re-exported here, as is the
registry.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.containerhold import CONTAINER_KINDS, refuse_if_container_held
from frostline.errors import ConflictError, DatabaseError, StateError
from frostline.timeutil import moment_or_now, now_ts
from frostline.validation import actor_name, optional_text
from frostline.vehiclehold import refuse_if_vehicle_held
from frostline.yard_registry import (
    _audit,
    _guard_no_historical_overlap,
    _resolve_appointment,
    create_spot,
    create_vehicle,
    set_spot_status,
    set_vehicle_status,
    update_setpoint,
)
from frostline.yard_reports import (
    REEFER_KINDS,
    SPOT_KINDS,
    SPOT_STATUSES,
    VEHICLE_KINDS,
    VEHICLE_STATUSES,
    dwell_report,
    get_spot,
    get_vehicle,
    list_spots,
    list_stays,
    list_vehicles,
    occupancy_report,
    parked_stay_row,
    reefer_report,
    spot_accepts,
    spot_row,
    stay_dict,
    vehicle_row,
)
from frostline.yard_schema import require_yard_schema

__all__ = [
    "REEFER_KINDS",
    "SPOT_KINDS",
    "SPOT_STATUSES",
    "VEHICLE_KINDS",
    "VEHICLE_STATUSES",
    "check_in",
    "check_out",
    "create_spot",
    "create_vehicle",
    "dwell_report",
    "get_spot",
    "get_vehicle",
    "link_appointment",
    "list_spots",
    "list_stays",
    "list_vehicles",
    "move_vehicle",
    "occupancy_report",
    "record_temp_check",
    "reefer_report",
    "set_spot_status",
    "set_vehicle_status",
    "update_setpoint",
]

Record = dict[str, Any]


# The shared operator-moment guard, under the name this domain uses.
_moment = moment_or_now


def _last_event_at(conn: sqlite3.Connection, stay_id: int, fallback: str) -> str:
    # Temperature checks are stay events too: the stay clock covers
    # them, so a move or check-out cannot precede the last check and
    # a check cannot be backdated before the last move.
    row = conn.execute(
        "SELECT MAX(at) AS last FROM ("
        "SELECT moved_at AS at FROM yard_moves WHERE stay_id = ? "
        "UNION ALL SELECT checked_at FROM yard_temp_checks WHERE stay_id = ?)",
        (stay_id, stay_id),
    ).fetchone()
    last = str(row["last"] or "") if row is not None else ""
    return max(last, fallback)


def _guard_spot_for(spot: sqlite3.Row, vehicle: sqlite3.Row) -> None:
    if spot["status"] != "active":
        raise StateError(f"yard spot {spot['code']} is {spot['status']}; nothing may park there")
    if not spot_accepts(str(spot["kind"]), str(vehicle["kind"])):
        raise StateError(
            f"yard spot {spot['code']} is a {spot['kind']} spot; "
            f"{vehicle['kind']} {vehicle['plate']} does not belong there"
        )
    if spot["parked_plate"] is not None:
        raise ConflictError(f"yard spot {spot['code']} already holds {spot['parked_plate']}")


def _record_move(  # noqa: PLR0917 - ledger row shape, like audit.record
    conn: sqlite3.Connection,
    stay_id: int,
    vehicle_id: int,
    from_spot_id: int | None,
    to_spot_id: int | None,
    kind: str,
    moved_at: str,
    actor: str | None,
    note: str,
) -> None:
    conn.execute(
        "INSERT INTO yard_moves (stay_id, vehicle_id, from_spot_id, to_spot_id, "
        "kind, moved_at, actor, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (stay_id, vehicle_id, from_spot_id, to_spot_id, kind, moved_at, actor_name(actor), note),
    )


def _refuse_if_container_equipment_held(conn: sqlite3.Connection, vehicle: sqlite3.Row) -> None:
    """Cargo fence: held containers are not handled in the yard."""
    if str(vehicle["kind"]) in CONTAINER_KINDS:
        refuse_if_container_held(conn, str(vehicle["plate"]))


def check_in(
    conn: sqlite3.Connection,
    plate: str,
    spot_code: str,
    *,
    at: str | None = None,
    appointment_number: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Park a vehicle on a spot, optionally serving an appointment."""
    require_yard_schema(conn)
    moment = _moment(at, field="check-in time")
    cleaned_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        vehicle = vehicle_row(conn, plate)
        if vehicle["status"] != "active":
            raise StateError(
                f"yard vehicle {vehicle['plate']} is {vehicle['status']}; it cannot check in"
            )
        if vehicle["stay_id"] is not None:
            raise ConflictError(
                f"yard vehicle {vehicle['plate']} is already parked on "
                f"{vehicle['spot_code']} since {vehicle['parked_since']}"
            )
        refuse_if_vehicle_held(conn, str(vehicle["plate"]))
        _refuse_if_container_equipment_held(conn, vehicle)
        spot = spot_row(conn, spot_code)
        _guard_spot_for(spot, vehicle)
        _guard_no_historical_overlap(conn, vehicle, spot, moment)
        appointment_id: int | None = None
        if appointment_number is not None:
            appointment_id = int(
                _resolve_appointment(conn, vehicle, appointment_number, spot)["id"]
            )
        cursor = conn.execute(
            "INSERT INTO yard_stays (vehicle_id, spot_id, appointment_id, "
            "checked_in_at, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (int(vehicle["id"]), int(spot["id"]), appointment_id, moment, cleaned_note, now_ts()),
        )
        stay_id = int(cursor.lastrowid or 0)
        _record_move(
            conn,
            stay_id,
            int(vehicle["id"]),
            None,
            int(spot["id"]),
            "check_in",
            moment,
            actor,
            cleaned_note,
        )
        _audit(
            conn,
            actor,
            "yard.check_in",
            "yard_vehicle",
            str(vehicle["plate"]),
            {
                "spot_code": spot["code"],
                "at": moment,
                "appointment_number": appointment_number or "",
            },
        )
        stay = parked_stay_row(conn, int(vehicle["id"]))
        if stay is None:  # just inserted in this transaction
            raise DatabaseError("yard check-in stay vanished inside its transaction")
        return stay_dict(stay)


def _parked_or_raise(conn: sqlite3.Connection, plate: str) -> tuple[sqlite3.Row, sqlite3.Row]:
    vehicle = vehicle_row(conn, plate)
    stay = parked_stay_row(conn, int(vehicle["id"]))
    if stay is None:
        raise StateError(f"yard vehicle {vehicle['plate']} is not parked in the yard")
    return vehicle, stay


# Moves and check-out live in ``yard_moves``; appointment links and
# reefer checks live in ``yard_stay_links`` (both split for size);
# re-exported here so callers see one yard module.
from frostline.yard_moves import check_out, move_vehicle  # noqa: E402
from frostline.yard_stay_links import link_appointment, record_temp_check  # noqa: E402
