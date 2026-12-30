"""Chambers and their permitted temperature bands.

A chamber is a temperature-controlled room with a permitted band
(minimum, target, maximum, all exact milli-degrees Celsius). Sensors
mounted in a chamber report readings; a reading outside the band opens
an *excursion*, further out-of-band readings extend it, and the first
reading back inside the band stamps its end time.

The work is split by concern: chamber creation and listing live
in :mod:`frostline.chambers_registry`, sensors in
:mod:`frostline.chambers_sensors`, readings in
:mod:`frostline.chambers_monitoring`, the excursion lifecycle in
:mod:`frostline.chambers_excursions`, the operational summary in
:mod:`frostline.chambers_summary`, and shared constants and row
helpers in :mod:`frostline.chambers_common`. Creation, listing,
sensor names, the summary, and the value-set constants are
re-exported here so callers have one import point for the
facility model.

Excursion lifecycle is deliberately manual at the end: returning to
range does not resolve anything by itself. An operator must
acknowledge the excursion and then resolve it with a note, so every
cold-chain incident has a named human and an explanation attached.
Severity comes only from grading thresholds the operator stated
for the chamber (minor/major deviation limits and a sustained
duration that escalates one grade); a chamber without stated
thresholds records excursions as ungraded, never silently graded
by built-in limits no standard sets.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.chambers_common import (
    CHAMBER_KINDS,
    CHAMBER_STATUSES,
    EXCURSION_SEVERITIES,
    EXCURSION_STATUSES,
    READING_SOURCES,
    SENSOR_STATUSES,
    SEVERITIES,
    UNGRADED,
    Record,
    chamber_row,
    validate_band,
    validate_grading,
)
from frostline.chambers_sensors import (
    add_sensor,
    calibrate_sensor,
    calibration_due,
    get_sensor,
    list_sensors,
    set_sensor_status,
)
from frostline.errors import StateError, ValidationError
from frostline.validation import require_choice, require_text

__all__ = [
    "CHAMBER_KINDS",
    "CHAMBER_STATUSES",
    "EXCURSION_SEVERITIES",
    "EXCURSION_STATUSES",
    "READING_SOURCES",
    "SENSOR_STATUSES",
    "SEVERITIES",
    "UNGRADED",
    "Record",
    "add_sensor",
    "calibrate_sensor",
    "calibration_due",
    "chamber_summary",
    "create_chamber",
    "get_chamber",
    "get_sensor",
    "list_chambers",
    "list_sensors",
    "set_sensor_status",
    "update_chamber",
]


def update_chamber(
    conn: sqlite3.Connection,
    code: str,
    *,
    name: str | None = None,
    kind: str | None = None,
    temp_min_milli: int | None = None,
    temp_max_milli: int | None = None,
    target_milli: int | None = None,
    severity_minor_limit_milli: int | None = None,
    severity_major_limit_milli: int | None = None,
    severity_sustained_minutes: int | None = None,
    status: str | None = None,
    actor: str | None = None,
) -> Record:
    """Update a chamber's name, kind, band, grading, or status.

    Band and grading changes apply to future readings only; recorded
    readings and excursions keep the meaning they had when they
    happened. Stating grading thresholds takes all three together.
    Decommissioning is refused while active sensors remain or an
    excursion is still unresolved, and a decommissioned chamber is
    terminal: it cannot be edited or brought back.
    """
    if all(
        value is None
        for value in (
            name,
            kind,
            temp_min_milli,
            temp_max_milli,
            target_milli,
            severity_minor_limit_milli,
            severity_major_limit_milli,
            severity_sustained_minutes,
            status,
        )
    ):
        raise ValidationError("nothing to update: pass at least one field to change")
    row = chamber_row(conn, code)
    if row["status"] == "decommissioned":
        raise StateError(f"chamber {row['code']} is decommissioned and cannot be changed")
    new_name = require_text(name, field="chamber name") if name is not None else str(row["name"])
    new_kind = (
        require_choice(kind, CHAMBER_KINDS, field="chamber kind")
        if kind is not None
        else str(row["kind"])
    )
    new_min = temp_min_milli if temp_min_milli is not None else int(row["temp_min_milli"])
    new_max = temp_max_milli if temp_max_milli is not None else int(row["temp_max_milli"])
    new_target = target_milli if target_milli is not None else int(row["target_milli"])
    validate_band(new_min, new_max, new_target)
    grading = validate_grading(
        severity_minor_limit_milli, severity_major_limit_milli, severity_sustained_minutes
    )
    new_grading = grading or (
        row["severity_minor_limit_milli"],
        row["severity_major_limit_milli"],
        row["severity_sustained_minutes"],
    )
    new_status = (
        require_choice(status, CHAMBER_STATUSES, field="chamber status")
        if status is not None
        else str(row["status"])
    )
    with db_module.transaction(conn):
        if new_status == "decommissioned" and row["status"] != "decommissioned":
            _guard_decommission(conn, row)
        conn.execute(
            "UPDATE chambers SET name = ?, kind = ?, temp_min_milli = ?, "
            "temp_max_milli = ?, target_milli = ?, severity_minor_limit_milli = ?, "
            "severity_major_limit_milli = ?, severity_sustained_minutes = ?, "
            "status = ? WHERE id = ?",
            (
                new_name,
                new_kind,
                new_min,
                new_max,
                new_target,
                new_grading[0],
                new_grading[1],
                new_grading[2],
                new_status,
                row["id"],
            ),
        )
        _audit(
            conn,
            actor,
            "update",
            str(row["code"]),
            {
                "name": new_name,
                "kind": new_kind,
                "temp_min_milli": new_min,
                "temp_max_milli": new_max,
                "target_milli": new_target,
                "severity_grading": list(new_grading) if grading else None,
                "status": new_status,
            },
        )
    return get_chamber(conn, str(row["code"]))


def _guard_decommission(conn: sqlite3.Connection, chamber: sqlite3.Row) -> None:
    active_sensors = conn.execute(
        "SELECT COUNT(*) AS n FROM sensors WHERE chamber_id = ? AND status = 'active'",
        (chamber["id"],),
    ).fetchone()
    if active_sensors is not None and int(active_sensors["n"]) > 0:
        raise StateError(
            f"chamber {chamber['code']} still has {active_sensors['n']} active "
            "sensor(s); retire or mark them faulty before decommissioning"
        )
    unresolved = conn.execute(
        "SELECT COUNT(*) AS n FROM excursions WHERE chamber_id = ? AND status != 'resolved'",
        (chamber["id"],),
    ).fetchone()
    if unresolved is not None and int(unresolved["n"]) > 0:
        raise StateError(
            f"chamber {chamber['code']} has {unresolved['n']} unresolved "
            "excursion(s); acknowledge and resolve them before decommissioning"
        )
    equipment = conn.execute(
        "SELECT COUNT(*) AS n FROM maintenance_equipment "
        "WHERE chamber_id = ? AND status != 'retired'",
        (chamber["id"],),
    ).fetchone()
    if equipment is not None and int(equipment["n"]) > 0:
        raise StateError(
            f"chamber {chamber['code']} still has {int(equipment['n'])} non-retired "
            "equipment item(s); retire them before decommissioning"
        )


# Chamber creation and listing live in chambers_registry (split
# for size); re-exported here so callers see one chambers module.
# update_chamber above reads _audit and get_chamber back from
# this namespace at call time, so this import must stay.
from frostline.chambers_registry import (  # noqa: E402
    _audit,
    create_chamber,
    get_chamber,
    list_chambers,
)

# The operational summary lives in chambers_summary (split for
# size); re-exported here so callers see one chambers module.
from frostline.chambers_summary import chamber_summary  # noqa: E402
