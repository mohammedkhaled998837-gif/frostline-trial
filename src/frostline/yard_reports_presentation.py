"""Yard vocabulary and row-to-dict presentation.

Split from :mod:`frostline.yard_reports` (which owns read-only
listing and re-exports the operator reports) so each module stays
reviewable. This module owns the kinds and statuses, whether a spot
accepts a vehicle, and how spot, vehicle, and stay rows are
presented to operators. Dwell minutes are whole minutes between
stored UTC timestamps.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.timeutil import minutes_between, parse_ts
from frostline.validation import format_temp

Record = dict[str, Any]

SPOT_KINDS: tuple[str, ...] = ("trailer", "container", "reefer_plug")
SPOT_STATUSES: tuple[str, ...] = ("active", "maintenance", "retired")
VEHICLE_KINDS: tuple[str, ...] = (
    "trailer",
    "container",
    "reefer_trailer",
    "reefer_container",
)
REEFER_KINDS: tuple[str, ...] = ("reefer_trailer", "reefer_container")
VEHICLE_STATUSES: tuple[str, ...] = ("active", "maintenance", "retired")
STAY_STATUSES: tuple[str, ...] = ("parked", "departed")

# A parked reefer with no temperature check inside this window is
# reported stale: four hours is two missed rounds on a two-hourly
# check cadence, long enough to be a real gap, short enough to act.
DEFAULT_STALE_CHECK_MINUTES = 240


def is_reefer(kind: str) -> bool:
    return kind in REEFER_KINDS


def spot_accepts(spot_kind: str, vehicle_kind: str) -> bool:
    """Whether equipment of ``vehicle_kind`` may park on ``spot_kind``."""
    if spot_kind == "reefer_plug":
        return is_reefer(vehicle_kind)
    if spot_kind == "trailer":
        return vehicle_kind in ("trailer", "reefer_trailer")
    return vehicle_kind in ("container", "reefer_container")


def spot_dict(row: sqlite3.Row) -> Record:
    return {
        "code": row["code"],
        "name": row["name"],
        "site_code": row["site_code"] or "",
        "kind": row["kind"],
        "status": row["status"],
        "occupied": row["parked_plate"] is not None,
        "parked_plate": row["parked_plate"] or "",
        "parked_since": row["parked_since"] or "",
        "note": row["note"],
        "created_at": row["created_at"],
        "retired_at": row["retired_at"],
    }


def vehicle_dict(row: sqlite3.Row) -> Record:
    setpoint = row["reefer_setpoint_milli"]
    return {
        "plate": row["plate"],
        "kind": row["kind"],
        "reefer": is_reefer(str(row["kind"])),
        "carrier_code": row["carrier_code"] or "",
        "carrier_name": row["carrier_name"] or "",
        "reefer_setpoint_milli": setpoint,
        "reefer_setpoint": format_temp(int(setpoint)) if setpoint is not None else "",
        "tolerance_milli": row["tolerance_milli"],
        "status": row["status"],
        "parked": row["stay_id"] is not None,
        "spot_code": row["spot_code"] or "",
        "plugged": row["spot_kind"] == "reefer_plug",
        "parked_since": row["parked_since"] or "",
        "appointment_number": row["appointment_number"] or "",
        "note": row["note"],
        "created_at": row["created_at"],
        "retired_at": row["retired_at"],
    }


def stay_dict(row: sqlite3.Row, *, as_of: str = "") -> Record:
    end = str(row["checked_out_at"] or as_of)
    dwell = None
    if end:
        dwell = max(
            0,
            minutes_between(parse_ts(str(row["checked_in_at"])), parse_ts(end)),
        )
    return {
        "id": row["id"],
        "plate": row["plate"],
        "vehicle_kind": row["vehicle_kind"],
        "carrier_code": row["carrier_code"] or "",
        "spot_code": row["spot_code"],
        "spot_kind": row["spot_kind"],
        "plugged": row["spot_kind"] == "reefer_plug",
        "appointment_number": row["appointment_number"] or "",
        "status": row["status"],
        "checked_in_at": row["checked_in_at"],
        "checked_out_at": row["checked_out_at"],
        "dwell_minutes": dwell,
        "note": row["note"],
    }
