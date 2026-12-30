"""Yard vehicles: trailers and containers registered by plate.

Split out of :mod:`frostline.yard_registry` (spots, reefer setpoint
tuning, and the stay-link guards), which re-exports these functions
so callers may import them from either module. Reefer kinds carry
an exact setpoint in milli-degrees; dry kinds must not, so the
excursion rule can never silently apply to a dry box. Retiring a
vehicle is terminal and refused while it is parked.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_temp_milli,
)
from frostline.yard_registry import (
    DEFAULT_TOLERANCE_MILLI,
    MAX_TOLERANCE_MILLI,
    Record,
    _audit,
    _table_present,
)
from frostline.yard_reports import (
    VEHICLE_KINDS,
    VEHICLE_STATUSES,
    is_reefer,
    vehicle_dict,
    vehicle_row,
)
from frostline.yard_schema import require_yard_schema


def _carrier_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    if not _table_present(conn, "dock_carriers"):
        raise DatabaseError("dock tables are missing; carriers cannot be resolved")
    cleaned = require_code(code, field="carrier code")
    row = conn.execute("SELECT * FROM dock_carriers WHERE code = ?", (cleaned,)).fetchone()
    if row is None:
        raise NotFoundError("carrier", cleaned)
    return row  # type: ignore[no-any-return]


def create_vehicle(
    conn: sqlite3.Connection,
    *,
    plate: str,
    kind: str = "trailer",
    carrier_code: str | None = None,
    reefer_setpoint_milli: int | None = None,
    tolerance_milli: int = DEFAULT_TOLERANCE_MILLI,
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Register a trailer or container by plate.

    Reefer kinds must carry a setpoint; dry kinds must not, so the
    excursion rule can never silently apply to a dry box. A carrier
    is optional: own-fleet equipment has none.
    """
    require_yard_schema(conn)
    cleaned = require_code(plate, field="plate")
    cleaned_kind = require_choice(kind, VEHICLE_KINDS, field="vehicle kind")
    tolerance = require_int_range(
        tolerance_milli, field="tolerance milli", minimum=0, maximum=MAX_TOLERANCE_MILLI
    )
    setpoint: int | None = None
    if is_reefer(cleaned_kind):
        if reefer_setpoint_milli is None:
            raise ValidationError(
                f"reefer vehicle {cleaned} needs a setpoint in milli-degrees Celsius"
            )
        setpoint = require_temp_milli(reefer_setpoint_milli, field="reefer setpoint")
    elif reefer_setpoint_milli is not None:
        raise ValidationError(
            f"dry vehicle {cleaned} cannot carry a reefer setpoint; "
            "register it as a reefer kind instead"
        )
    with db_module.transaction(conn):
        carrier_id: int | None = None
        if carrier_code is not None:
            carrier = _carrier_row(conn, carrier_code)
            if carrier["status"] == "closed":
                raise StateError(f"carrier {carrier['code']} is closed; vehicles cannot join it")
            carrier_id = int(carrier["id"])
        existing = conn.execute(
            "SELECT id FROM yard_vehicles WHERE plate = ?", (cleaned,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"yard vehicle {cleaned} already exists")
        conn.execute(
            "INSERT INTO yard_vehicles (plate, kind, carrier_id, reefer_setpoint_milli, "
            "tolerance_milli, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned,
                cleaned_kind,
                carrier_id,
                setpoint,
                tolerance,
                optional_text(note, field="note"),
                now_ts(),
            ),
        )
        _audit(
            conn,
            actor,
            "yard.vehicle.create",
            "yard_vehicle",
            cleaned,
            {"kind": cleaned_kind, "carrier_code": carrier_code or "", "setpoint_milli": setpoint},
        )
        return vehicle_dict(vehicle_row(conn, cleaned))


def set_vehicle_status(
    conn: sqlite3.Connection, plate: str, *, status: str, actor: str | None = None
) -> Record:
    """Move a vehicle between active, maintenance, and retired.

    Retiring is terminal and refused while the vehicle is parked;
    maintenance may be declared in the yard (that is often where the
    work happens) but blocks the next check-in.
    """
    require_yard_schema(conn)
    cleaned_status = require_choice(status, VEHICLE_STATUSES, field="status")
    with db_module.transaction(conn):
        vehicle = vehicle_row(conn, plate)
        if cleaned_status == vehicle["status"]:
            return vehicle_dict(vehicle)
        if vehicle["status"] == "retired":
            raise StateError(f"yard vehicle {vehicle['plate']} is retired and cannot change status")
        if cleaned_status == "retired" and vehicle["stay_id"] is not None:
            raise StateError(
                f"yard vehicle {vehicle['plate']} is parked on {vehicle['spot_code']}; "
                "check it out before retiring"
            )
        conn.execute(
            "UPDATE yard_vehicles SET status = ?, retired_at = ? WHERE id = ?",
            (
                cleaned_status,
                now_ts() if cleaned_status == "retired" else "",
                int(vehicle["id"]),
            ),
        )
        _audit(
            conn,
            actor,
            "yard.vehicle.status",
            "yard_vehicle",
            str(vehicle["plate"]),
            {"from": vehicle["status"], "to": cleaned_status},
        )
        return vehicle_dict(vehicle_row(conn, str(vehicle["plate"])))
