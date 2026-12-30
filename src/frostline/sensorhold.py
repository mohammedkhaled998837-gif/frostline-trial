"""Sensor holds: which sensors are not to be trusted, and why.

A sensor hold is the register entry behind a simple operator
question -- may this sensor's readings drive excursions and
alerts today? Placing a hold records the category (calibration,
drift, damage, communication, power, other), how severe the
finding is (minor, major, critical), why the sensor was fenced
off, an optional note, and an optional review date. At most one
hold per sensor is ``active``; placing a second is a conflict
naming the hold already in force. Releasing keeps the row for
history, with who released it and why, and frees the sensor for
a later hold. A released hold cannot change.

The sensor is keyed by code text. When the sensor register
exists the sensor must be real (duplicate twins, a non-canonical
register code, and unknown statuses fail closed); a retired
sensor takes no new hold, while rewording or releasing an
existing one stays open as history-keeping. A sensor already in
``faulty`` status may still be held -- that is exactly when the
fence matters. Releasing an orphan hold -- one whose sensor the
register does not hold -- also stays open, as the repair path.
Reading services enforce the register through
:func:`refuse_if_sensor_held`; a database from before the
sensor-hold migration has no table and records readings as
before, while corrupt stored holds fail closed rather than
vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical sensor code, category, severity, reason,
note, review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two
active holds for one sensor are likewise incoherent, because
placing refuses that shape and only a hand-restored row can
make it. The cleaners and field order live in
:mod:`frostline.sensorhold_common` and are re-exported here, so
the snapshot importer can spell the same judgements once.
"""

from __future__ import annotations

import sqlite3

from frostline import audit, holds_service
from frostline.holds_common import MAX_ID, MAX_NOTE, MAX_REASON, SEVERITIES, STATUSES
from frostline.sensorhold_common import _CLEANERS, CATEGORIES, FIELDS
from frostline.sensorhold_schema import require_sensorhold_schema, sensorhold_present

Connection = sqlite3.Connection

SENSOR_STATUSES: tuple[str, ...] = ("active", "faulty", "retired")

__all__ = [
    "CATEGORIES",
    "FIELDS",
    "MAX_ID",
    "MAX_NOTE",
    "MAX_REASON",
    "SEVERITIES",
    "STATUSES",
    "check_sensor_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_sensor_held",
    "release_hold",
    "update_hold",
]

_SPEC = holds_service.hold_register(
    table="sensor_holds",
    code_field="sensor_code",
    code_label="sensor code",
    label="sensor hold",
    key_noun="sensor",
    register_noun="sensor",
    hold_kind="",
    refuse_tail="readings from it must not be trusted",
    status_label="sensor hold status",
    register_table="sensors",
    register_statuses=SENSOR_STATUSES,
    blocked_status="retired",
    judge_all_rows=True,
    require_schema=require_sensorhold_schema,
    schema_present=sensorhold_present,
    cleaners=_CLEANERS,
    audit=audit.entity_recorder("sensor_hold", "sensor_hold"),
)


# Get, update, and release name no register code, so they bind
# from the shared operations; place, list, and check bind from
# the shared code operations, which rebuild the signature
# around sensor_code and the calibration category default.
get_hold, update_hold, release_hold, place_hold, list_holds, check_sensor_hold = (
    holds_service.bind_hold_operations(
        _SPEC,
        code_param="sensor_code",
        check_name="check_sensor_hold",
        default_category="calibration",
    )
)


def refuse_if_sensor_held(conn: Connection, sensor_code: str) -> None:
    """Refuse readings and alerts for a sensor under a hold.

    For reading services to call inside their transaction. A
    database from before the sensor-hold migration has no table
    and records readings as before; when the table exists its
    rows are judged fail-closed, so a corrupt stored hold blocks
    rather than vanishing. The sensor code is judged and
    canonicalised here, so a lookalike spelling cannot slip
    past the register.
    """
    holds_service.refuse_if_held(_SPEC, conn, sensor_code)
