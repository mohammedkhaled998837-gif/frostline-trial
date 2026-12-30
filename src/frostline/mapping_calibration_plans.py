"""Sensor calibration plans: set and read a sensor's plan.

Split from :mod:`frostline.mapping_calibration` at the plan seam;
the public names are re-exported there so callers keep one import
point. The shared tolerance bound and audit recorder live here
because the certificate ledger in the original module reads them
back through its bottom re-export. A plan's interval and tolerance
are the operator's stated values, from the manufacturer guidance
or the site HACCP plan; there are no built-in defaults to fall
back on, and a stored plan keeps the values it was set with.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import Record, sensor_row
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.mapping_schema import require_mapping_schema
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import (
    format_temp,
    optional_text,
    require_int_range,
)

_MAX_TOLERANCE_MILLI = 20_000

_audit = audit.entity_recorder("sensor", "mapping.calibration")


def _tolerance(value: int, *, field: str = "tolerance") -> int:
    return require_int_range(value, field=field, minimum=0, maximum=_MAX_TOLERANCE_MILLI)


def set_calibration_plan(
    conn: sqlite3.Connection,
    sensor_code: str,
    *,
    interval_days: int,
    tolerance_milli: int,
    provider: str = "",
    active: bool = True,
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Create or update a sensor's calibration plan.

    ``interval_days`` and ``tolerance_milli`` are required and must
    be stated explicitly, from the manufacturer guidance or the
    site HACCP plan; Frostline supplies neither value.
    """
    require_mapping_schema(conn)
    if not isinstance(active, bool):
        raise ValidationError(f"active must be true or false, got {active!r}")
    interval = require_int_range(interval_days, field="interval days", minimum=1, maximum=3650)
    tolerance = _tolerance(tolerance_milli)
    clean_provider = optional_text(provider, field="provider", max_length=200)
    clean_note = optional_text(note, field="note")
    stamp = now_ts()
    with db_module.transaction(conn):
        sensor = sensor_row(conn, sensor_code)
        if sensor["status"] == "retired":
            raise StateError(f"sensor {sensor['code']} is retired; it needs no plan")
        conn.execute(
            "INSERT INTO sensor_calibration_plans (sensor_id, interval_days, "
            "tolerance_milli, provider, active, note, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(sensor_id) DO UPDATE SET interval_days = excluded.interval_days, "
            "tolerance_milli = excluded.tolerance_milli, provider = excluded.provider, "
            "active = excluded.active, note = excluded.note, updated_at = excluded.updated_at",
            (
                sensor["id"],
                interval,
                tolerance,
                clean_provider,
                1 if active else 0,
                clean_note,
                stamp,
                stamp,
            ),
        )
        _audit(
            conn,
            actor,
            "plan",
            str(sensor["code"]),
            {"interval_days": interval, "tolerance_milli": tolerance},
        )
    return get_calibration_plan(conn, sensor_code)


def get_calibration_plan(conn: sqlite3.Connection, sensor_code: str) -> Record:
    require_mapping_schema(conn)
    sensor = sensor_row(conn, sensor_code)
    row = conn.execute(
        "SELECT p.*, s.code AS sensor_code FROM sensor_calibration_plans p "
        "JOIN sensors s ON s.id = p.sensor_id WHERE p.sensor_id = ?",
        (sensor["id"],),
    ).fetchone()
    if row is None:
        raise NotFoundError("calibration plan", str(sensor["code"]))
    record = row_to_dict(row)
    record["active"] = bool(row["active"])
    record["tolerance"] = format_temp(int(row["tolerance_milli"]))
    return record
