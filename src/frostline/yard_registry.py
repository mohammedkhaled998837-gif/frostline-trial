"""Yard registry: spots that stays park against, and stay guards.

Spots are painted slots (trailer, container, reefer-plug); retiring
one is terminal and refused while a vehicle is parked on it.
Vehicle registration and status live in
:mod:`frostline.yard_vehicles` and are re-exported here, as are
the stay-link guards in :mod:`frostline.yard_stay_guards`; reefer
setpoint tuning stays with the tolerance constants below. The stay
lifecycle itself lives in :mod:`frostline.yard`, which re-exports
these functions.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import DatabaseError, StateError
from frostline.sites_common import insert_coded_register, open_site_id
from frostline.timeutil import now_ts
from frostline.validation import (
    require_choice,
    require_code,
    require_int_range,
    require_temp_milli,
)
from frostline.yard_reports import (
    SPOT_KINDS,
    SPOT_STATUSES,
    is_reefer,
    spot_dict,
    spot_row,
    vehicle_dict,
    vehicle_row,
)
from frostline.yard_schema import require_yard_schema

Record = dict[str, Any]

# Tolerance beyond twenty degrees would make the excursion flag
# meaningless; the schema enforces the same bound.
MAX_TOLERANCE_MILLI = 20_000
DEFAULT_TOLERANCE_MILLI = 2_000


# Full-action recorder for the stay/vehicle modules, which pass the
# entity explicitly; registry-local mutations use the suffix forms.
_audit = audit.record
_audit_spot = audit.entity_recorder("yard_spot", "yard.spot")
_audit_vehicle = audit.entity_recorder("yard_vehicle", "yard.vehicle")


def create_spot(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str = "",
    site_code: str | None = None,
    kind: str = "trailer",
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Register a yard spot, optionally at a site."""
    require_yard_schema(conn)
    cleaned = require_code(code, field="spot code")
    cleaned_kind = require_choice(kind, SPOT_KINDS, field="spot kind")
    with db_module.transaction(conn):
        if site_code is not None and not _table_present(conn, "sites"):
            raise DatabaseError("sites table is missing; spots cannot name a site")
        site_id = open_site_id(conn, site_code, noun="spots")
        insert_coded_register(
            conn,
            "yard_spots",
            noun="yard spot",
            code=cleaned,
            name=name,
            name_field="spot name",
            site_id=site_id,
            kind=cleaned_kind,
            note=note,
        )
        _audit_spot(
            conn, actor, "create", cleaned, {"kind": cleaned_kind, "site_code": site_code or ""}
        )
        return spot_dict(spot_row(conn, cleaned))


def set_spot_status(
    conn: sqlite3.Connection, code: str, *, status: str, actor: str | None = None
) -> Record:
    """Move a spot between active, maintenance, and retired.

    Retiring and maintenance are refused while a vehicle is parked
    on the spot; retiring is terminal.
    """
    require_yard_schema(conn)
    cleaned_status = require_choice(status, SPOT_STATUSES, field="status")
    with db_module.transaction(conn):
        spot = spot_row(conn, code)
        if cleaned_status == spot["status"]:
            return spot_dict(spot)
        if spot["status"] == "retired":
            raise StateError(f"yard spot {spot['code']} is retired and cannot change status")
        if cleaned_status in ("maintenance", "retired") and spot["parked_plate"] is not None:
            raise StateError(
                f"yard spot {spot['code']} has {spot['parked_plate']} parked on it; "
                "move or check it out first"
            )
        conn.execute(
            "UPDATE yard_spots SET status = ?, retired_at = ? WHERE id = ?",
            (cleaned_status, now_ts() if cleaned_status == "retired" else "", int(spot["id"])),
        )
        _audit_spot(
            conn, actor, "status", str(spot["code"]), {"from": spot["status"], "to": cleaned_status}
        )
        return spot_dict(spot_row(conn, str(spot["code"])))


def update_setpoint(
    conn: sqlite3.Connection,
    plate: str,
    *,
    reefer_setpoint_milli: int,
    tolerance_milli: int | None = None,
    actor: str | None = None,
) -> Record:
    """Change a reefer's setpoint (and optionally its tolerance).

    Past temperature checks keep their snapshotted setpoint, so this
    never rewrites excursion history.
    """
    require_yard_schema(conn)
    setpoint = require_temp_milli(reefer_setpoint_milli, field="reefer setpoint")
    with db_module.transaction(conn):
        vehicle = vehicle_row(conn, plate)
        if not is_reefer(str(vehicle["kind"])):
            raise StateError(f"yard vehicle {vehicle['plate']} is not a reefer; it has no setpoint")
        if vehicle["status"] == "retired":
            raise StateError(f"yard vehicle {vehicle['plate']} is retired")
        tolerance = (
            int(vehicle["tolerance_milli"])
            if tolerance_milli is None
            else require_int_range(
                tolerance_milli,
                field="tolerance milli",
                minimum=0,
                maximum=MAX_TOLERANCE_MILLI,
            )
        )
        conn.execute(
            "UPDATE yard_vehicles SET reefer_setpoint_milli = ?, tolerance_milli = ? WHERE id = ?",
            (setpoint, tolerance, int(vehicle["id"])),
        )
        _audit_vehicle(
            conn,
            actor,
            "setpoint",
            str(vehicle["plate"]),
            {
                "from_milli": vehicle["reefer_setpoint_milli"],
                "to_milli": setpoint,
                "tolerance_milli": tolerance,
            },
        )
        return vehicle_dict(vehicle_row(conn, str(vehicle["plate"])))


# Stay-link guards live in ``yard_stay_guards`` (split for size);
# re-exported here so callers see one registry module. This import
# must precede ``yard_vehicles`` below, which reads
# ``_table_present`` from this module while it is still loading.
from frostline.yard_stay_guards import _appointment_row as _appointment_row  # noqa: E402, PLC0414
from frostline.yard_stay_guards import (  # noqa: E402
    _guard_no_historical_overlap as _guard_no_historical_overlap,  # noqa: PLC0414
)
from frostline.yard_stay_guards import _resolve_appointment as _resolve_appointment  # noqa: E402, PLC0414
from frostline.yard_stay_guards import _table_present as _table_present  # noqa: E402, PLC0414

# Vehicles live in ``yard_vehicles`` (split for size); re-exported
# here so callers see one registry module. The import sits at the
# bottom because ``yard_vehicles`` reads the shared helpers above.
from frostline.yard_vehicles import _carrier_row as _carrier_row  # noqa: E402, PLC0414
from frostline.yard_vehicles import create_vehicle as create_vehicle  # noqa: E402, PLC0414
from frostline.yard_vehicles import set_vehicle_status as set_vehicle_status  # noqa: E402, PLC0414
