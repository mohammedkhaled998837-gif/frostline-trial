"""Sensors mounted in chambers: registration, status, calibration.

Split from :mod:`frostline.chambers`; the public names are re-exported
there so existing callers keep working. A sensor's status governs
whether its readings are trusted evidence: only active sensors may
report, faulty is always reachable, and retired is terminal.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import (
    SENSOR_STATUSES,
    Record,
    chamber_filter,
    chamber_row,
    sensor_dict,
    sensor_row,
)
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.timeutil import normalize_ts, now_ts, parse_ts, require_not_future
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
)
from frostline.validation_query import presented_choice_page

_audit = audit.entity_recorder("sensor", "sensor")


def add_sensor(
    conn: sqlite3.Connection,
    *,
    chamber_code: str,
    code: str,
    name: str = "",
    installed_at: str | None = None,
    last_calibrated_at: str | None = None,
    calibration_due_at: str | None = None,
    actor: str | None = None,
) -> Record:
    chamber = chamber_row(conn, chamber_code)
    if chamber["status"] == "decommissioned":
        raise StateError(f"chamber {chamber['code']} is decommissioned; sensors cannot be added")
    normalized = require_code(code, field="sensor code")
    clean_name = optional_text(name, field="sensor name", max_length=200)
    installed = normalize_ts(installed_at, field="installed at") if installed_at else ""
    calibrated = (
        normalize_ts(last_calibrated_at, field="last calibrated at") if last_calibrated_at else ""
    )
    due = normalize_ts(calibration_due_at, field="calibration due at") if calibration_due_at else ""
    if calibrated and due and parse_ts(due) <= parse_ts(calibrated):
        raise ValidationError("calibration due date must be after the last calibration date")
    with db_module.transaction(conn):
        existing = conn.execute("SELECT id FROM sensors WHERE code = ?", (normalized,)).fetchone()
        if existing is not None:
            raise ConflictError(f"sensor code already exists: {normalized}")
        conn.execute(
            "INSERT INTO sensors (chamber_id, code, name, installed_at, "
            "last_calibrated_at, calibration_due_at, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'active', ?)",
            (chamber["id"], normalized, clean_name, installed, calibrated, due, now_ts()),
        )
        _audit(conn, actor, "create", normalized, {"chamber_code": str(chamber["code"])})
    return get_sensor(conn, normalized)


def get_sensor(conn: sqlite3.Connection, code: str) -> Record:
    return sensor_dict(sensor_row(conn, code))


def list_sensors(
    conn: sqlite3.Connection,
    *,
    chamber_code: str | None = None,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Record]:
    clauses, params = chamber_filter(conn, chamber_code=chamber_code, column="s.chamber_id")
    return presented_choice_page(
        conn,
        "SELECT s.*, c.code AS chamber_code FROM sensors s JOIN chambers c ON c.id = s.chamber_id",
        (("s.status", status, SENSOR_STATUSES, "sensor status"),),
        clauses=clauses,
        params=params,
        order_by="s.code",
        limit=limit,
        offset=offset,
        present=sensor_dict,
    )


def set_sensor_status(
    conn: sqlite3.Connection,
    code: str,
    *,
    status: str,
    actor: str | None = None,
) -> Record:
    """Move a sensor between active, faulty, and retired.

    Retired is terminal. A sensor with an unresolved excursion cannot
    be retired, because retiring it would strand the incident with no
    way for readings to close it; marking it faulty is always allowed,
    since that is exactly what a failing probe needs.
    """
    new_status = require_choice(status, SENSOR_STATUSES, field="sensor status")
    with db_module.transaction(conn):
        sensor = sensor_row(conn, code)
        if sensor["status"] == "retired" and new_status != "retired":
            raise StateError(f"sensor {sensor['code']} is retired and cannot return to service")
        if new_status == "retired" and sensor["status"] != "retired":
            unresolved = conn.execute(
                "SELECT COUNT(*) AS n FROM excursions WHERE sensor_id = ? AND status != 'resolved'",
                (sensor["id"],),
            ).fetchone()
            if unresolved is not None and int(unresolved["n"]) > 0:
                raise StateError(
                    f"sensor {sensor['code']} has {unresolved['n']} unresolved "
                    "excursion(s); resolve them before retiring the sensor"
                )
        conn.execute("UPDATE sensors SET status = ? WHERE id = ?", (new_status, sensor["id"]))
        _audit(
            conn,
            actor,
            "status",
            str(sensor["code"]),
            {"from": str(sensor["status"]), "to": new_status},
        )
    return get_sensor(conn, str(sensor["code"]))


def calibrate_sensor(
    conn: sqlite3.Connection,
    code: str,
    *,
    calibrated_at: str | None = None,
    due_at: str | None = None,
    interval_days: int | None = None,
    actor: str | None = None,
) -> Record:
    """Record a calibration and schedule the next one.

    The operator states the next due date, either as ``due_at`` or
    as ``interval_days`` counted from the calibration time, taken
    from the manufacturer's guidance or the site's HACCP plan.
    Frostline invents no interval: with neither stated the
    calibration is refused and nothing is written.
    """
    if not due_at and interval_days is None:
        raise ValidationError(
            "state the next calibration due date or the interval in days "
            "from the manufacturer guidance or the site HACCP plan; "
            "no default calibration interval is assumed"
        )
    calibrated_text = (
        require_not_future(calibrated_at, field="calibrated at") if calibrated_at else now_ts()
    )
    if due_at:
        due_text = normalize_ts(due_at, field="calibration due at")
    else:
        interval = require_positive_int(interval_days, field="interval days")  # type: ignore[arg-type]
        due_moment = parse_ts(calibrated_text) + timedelta(days=interval)
        due_text = due_moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    if parse_ts(due_text) <= parse_ts(calibrated_text):
        raise ValidationError("calibration due date must be after the calibration date")
    with db_module.transaction(conn):
        sensor = sensor_row(conn, code)
        if sensor["status"] == "retired":
            raise StateError(f"sensor {sensor['code']} is retired and cannot be calibrated")
        conn.execute(
            "UPDATE sensors SET last_calibrated_at = ?, calibration_due_at = ? WHERE id = ?",
            (calibrated_text, due_text, sensor["id"]),
        )
        _audit(
            conn,
            actor,
            "calibrate",
            str(sensor["code"]),
            {"calibrated_at": calibrated_text, "calibration_due_at": due_text},
        )
    return get_sensor(conn, str(sensor["code"]))


def calibration_due(
    conn: sqlite3.Connection,
    *,
    within_days: int = 30,
    as_of: str | None = None,
) -> list[Record]:
    """Sensors due for calibration within a window, most urgent first.

    Retired sensors are excluded. A sensor with no due date on record
    is reported as due now (``never_calibrated``) rather than silently
    skipped, because unknown calibration is itself a finding.
    """
    window = require_non_negative_int(within_days, field="within days")
    as_of_moment = parse_ts(as_of, field="as of") if as_of else parse_ts(now_ts())
    horizon = as_of_moment + timedelta(days=window)
    rows = conn.execute(
        "SELECT s.*, c.code AS chamber_code FROM sensors s "
        "JOIN chambers c ON c.id = s.chamber_id WHERE s.status != 'retired' ORDER BY s.code"
    ).fetchall()
    due: list[Record] = []
    for row in rows:
        record = sensor_dict(row)
        due_text = str(row["calibration_due_at"])
        if not due_text:
            record.update(never_calibrated=True, overdue=True, days_until_due=None)
            due.append(record)
            continue
        due_moment = parse_ts(due_text)
        if due_moment > horizon:
            continue
        record["never_calibrated"] = False
        record["overdue"] = due_moment < as_of_moment
        record["days_until_due"] = (due_moment.date() - as_of_moment.date()).days
        due.append(record)
    due.sort(key=lambda item: (item["days_until_due"] is not None, item["days_until_due"] or 0))
    return due
