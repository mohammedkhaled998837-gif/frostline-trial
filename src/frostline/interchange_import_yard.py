"""Yard handlers for snapshot import (format version 9).

Spots are keyed by code, vehicles by plate, stays by plate and
check-in time. Moves and temperature checks are append-only
ledgers keyed by the stay they belong to, consumed one-for-one
when identical rows repeat. A retired spot or vehicle and a
departed stay are terminal: an identical re-import converges,
any rewrite is refused, and new stays, moves, or checks cannot
be added under a pre-existing retired vehicle or spot or a
departed stay (restoring finished history into a fresh database
still works, because the parents arrive in the same document).

Validation mirrors the yard service: reefer kinds carry a
setpoint and dry kinds never do, a spot or vehicle with a vehicle
parked on it cannot retire, and new records cannot join a closed
site or carrier. Stays, moves, and temperature checks live in
``interchange_import_yard_stays``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import StateError, ValidationError
from frostline.interchange_import_common import (
    _check_retired,
    _existing_row,
    _int,
    _opt_int,
    _opt_timestamp,
    _optional_code,
    _resolve_code_optional,
    _terminal_field_upsert,
    _text,
)
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_temp_milli,
)
from frostline.yard_registry import MAX_TOLERANCE_MILLI
from frostline.yard_reports import (
    SPOT_KINDS,
    SPOT_STATUSES,
    VEHICLE_KINDS,
    VEHICLE_STATUSES,
    is_reefer,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_yard_spots(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "site_id", "kind", "status", "note", "retired_at")

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="spot code")
        site_code = _optional_code(row, "site_code")
        site_id = _resolve_code_optional(imp.conn, "sites", "site", site_code)
        if site_code:
            site = _existing_row(imp.conn, "sites", "code", site_code)
            if site is None:  # resolved above; fail closed regardless
                raise ValidationError(f"unknown site {site_code!r}")
            existing_row = _existing_row(imp.conn, "yard_spots", "code", code)
            identical = existing_row is not None and int(existing_row["site_id"] or 0) == site_id
            if (
                str(site["status"]) == "closed"
                and not imp.was_created("sites", site_code)
                and not identical
                and (existing_row is None or imp.on_conflict == "update")
            ):
                raise StateError(f"site {site_code} is closed; spots cannot be added there")
        status = require_choice(
            _text(row, "status", default="active"), SPOT_STATUSES, field="status"
        )
        retired_at = _opt_timestamp(row, "retired_at")
        _check_retired(f"yard spot {code}", status, retired_at)
        values = (
            optional_text(_text(row, "name"), field="spot name"),
            site_id,
            require_choice(_text(row, "kind", default="trailer"), SPOT_KINDS, field="spot kind"),
            status,
            optional_text(_text(row, "note"), field="note"),
            retired_at,
        )
        existing_row = _existing_row(imp.conn, "yard_spots", "code", code)
        existing = int(existing_row["id"]) if existing_row is not None else None
        if status in ("maintenance", "retired") and existing is not None:
            parked = imp.conn.execute(
                "SELECT v.plate FROM yard_stays st "
                "JOIN yard_vehicles v ON v.id = st.vehicle_id "
                "WHERE st.spot_id = ? AND st.status = 'parked'",
                (existing,),
            ).fetchone()
            identical = existing_row is not None and values == tuple(
                existing_row[field] for field in fields
            )
            if parked is not None and not identical and imp.on_conflict == "update":
                raise StateError(
                    f"yard spot {code} has {parked['plate']} parked on it; "
                    "move or check it out first"
                )
        _terminal_field_upsert(
            imp,
            "yard_spots",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"yard spot {code}",
            terminal_statuses=("retired",),
            key_field="code",
            insert_split=5,
        )

    imp._each("yard_spots", rows, handle)


def import_yard_vehicles(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "kind",
        "carrier_id",
        "reefer_setpoint_milli",
        "tolerance_milli",
        "status",
        "note",
        "retired_at",
    )

    def handle(row: dict[str, Any]) -> None:
        plate = require_code(_text(row, "plate"), field="plate")
        kind = require_choice(
            _text(row, "kind", default="trailer"), VEHICLE_KINDS, field="vehicle kind"
        )
        carrier_code = _optional_code(row, "carrier_code")
        carrier_id = _resolve_code_optional(imp.conn, "dock_carriers", "carrier", carrier_code)
        setpoint_raw = _opt_int(row, "reefer_setpoint_milli")
        if is_reefer(kind):
            if setpoint_raw is None:
                raise ValidationError(
                    f"reefer vehicle {plate} needs a setpoint in milli-degrees Celsius"
                )
            setpoint: int | None = require_temp_milli(setpoint_raw, field="reefer setpoint")
        elif setpoint_raw is not None:
            raise ValidationError(
                f"dry vehicle {plate} cannot carry a reefer setpoint; "
                "register it as a reefer kind instead"
            )
        else:
            setpoint = None
        status = require_choice(
            _text(row, "status", default="active"), VEHICLE_STATUSES, field="status"
        )
        retired_at = _opt_timestamp(row, "retired_at")
        _check_retired(f"yard vehicle {plate}", status, retired_at)
        values = (
            kind,
            carrier_id,
            setpoint,
            require_int_range(
                _int(row, "tolerance_milli", default=2000),
                field="tolerance milli",
                minimum=0,
                maximum=MAX_TOLERANCE_MILLI,
            ),
            status,
            optional_text(_text(row, "note"), field="note"),
            retired_at,
        )
        existing_row = _existing_row(imp.conn, "yard_vehicles", "plate", plate)
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if carrier_code and not identical and (existing is None or imp.on_conflict == "update"):
            carrier = _existing_row(imp.conn, "dock_carriers", "code", carrier_code)
            if carrier is None:  # resolved above; fail closed regardless
                raise ValidationError(f"unknown carrier {carrier_code!r}")
            if str(carrier["status"]) == "closed" and not imp.was_created(
                "dock_carriers", carrier_code
            ):
                raise StateError(f"carrier {carrier_code} is closed; vehicles cannot join it")
        if status == "retired" and existing is not None and not identical:
            parked = imp.conn.execute(
                "SELECT id FROM yard_stays WHERE vehicle_id = ? AND status = 'parked'",
                (existing,),
            ).fetchone()
            if parked is not None and imp.on_conflict == "update":
                raise StateError(
                    f"yard vehicle {plate} is parked in the yard; check it out before retiring"
                )
        _terminal_field_upsert(
            imp,
            "yard_vehicles",
            plate,
            existing_row,
            fields,
            values,
            row,
            label=f"yard vehicle {plate}",
            terminal_statuses=("retired",),
            key_field="plate",
            insert_split=6,
        )

    imp._each("yard_vehicles", rows, handle)
