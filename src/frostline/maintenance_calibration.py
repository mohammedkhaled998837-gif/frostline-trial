"""Sensor calibration records for the maintenance unit.

Split from :mod:`frostline.maintenance`, which re-exports these names.
Recording a calibration moves the sensor's own fields through the
chambers service and writes a certificate history row in the same
transaction, so the two never disagree.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.chambers_sensors import _audit as _audit_sensor
from frostline.chambers_sensors import calibrate_sensor, calibration_due
from frostline.errors import NotFoundError, ValidationError
from frostline.maintenance_schema import require_maintenance_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_code

Connection = sqlite3.Connection
Record = dict[str, Any]


def list_calibration_due(
    conn: Connection, *, within_days: int = 30, as_of: str | None = None
) -> list[Record]:
    """Sensors due for calibration, with certificate history counts."""
    require_maintenance_schema(conn)
    records = calibration_due(conn, within_days=within_days, as_of=as_of)
    for record in records:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM maintenance_calibrations WHERE sensor_id = ?",
            (record["id"],),
        ).fetchone()
        record["calibration_records"] = int(count["n"]) if count is not None else 0
    return records


def record_calibration(
    conn: Connection,
    sensor_code: str,
    *,
    calibrated_at: str | None = None,
    due_at: str | None = None,
    interval_days: int | None = None,
    certificate_ref: str = "",
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Record a calibration; sensor fields move via the chambers service.

    The next due date is the operator's to state, as ``due_at`` or
    ``interval_days`` from the manufacturer guidance or the site
    HACCP plan. With neither stated the record is refused before
    anything is written; no interval is invented.
    """
    require_maintenance_schema(conn)
    if not due_at and interval_days is None:
        raise ValidationError(
            "state the next calibration due date or the interval in days "
            "from the manufacturer guidance or the site HACCP plan; "
            "no default calibration interval is assumed"
        )
    normalized = require_code(sensor_code, field="sensor code")
    clean_cert = optional_text(certificate_ref, field="certificate ref", max_length=100)
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        sensor = conn.execute("SELECT id FROM sensors WHERE code = ?", (normalized,)).fetchone()
        if sensor is None:
            raise NotFoundError("sensor", normalized)
        updated = calibrate_sensor(
            conn,
            normalized,
            calibrated_at=calibrated_at,
            due_at=due_at,
            interval_days=interval_days,
            actor=actor,
        )
        cursor = conn.execute(
            "INSERT INTO maintenance_calibrations (sensor_id, calibrated_at, due_at, "
            "calibrated_by, certificate_ref, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                sensor["id"],
                updated["last_calibrated_at"],
                updated["calibration_due_at"],
                actor or "operator",
                clean_cert,
                clean_note,
                now_ts(),
            ),
        )
        _audit_sensor(conn, actor, "calibrate", normalized, {"certificate_ref": clean_cert})
        history_id = int(cursor.lastrowid or 0)
    return {
        "id": history_id,
        "sensor_code": normalized,
        "chamber_code": updated.get("chamber_code"),
        "calibrated_at": updated["last_calibrated_at"],
        "due_at": updated["calibration_due_at"],
        "certificate_ref": clean_cert,
        "note": clean_note,
    }
