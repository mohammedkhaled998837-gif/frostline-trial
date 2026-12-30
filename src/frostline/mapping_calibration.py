"""Sensor calibration programme: plans and the certificate ledger.

Split from :mod:`frostline.mapping` at the calibration seam; the
public names are re-exported there so callers have one import point.
Each certificate records the signed error found and the error left
behind, both exact milli-degrees, so drift between visits is a
measured number rather than an opinion. Recording a certificate
also refreshes the sensor row's calibration summary dates, which is
what the chamber reports and the doctor already read. A failed
calibration marks the sensor faulty in the same transaction: a
probe that cannot be brought within tolerance must stop being
trusted evidence immediately, not at the next review.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from frostline import db as db_module
from frostline.chambers_common import Record, sensor_row
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.mapping_schema import require_mapping_schema
from frostline.timeutil import format_ts, now_ts, parse_ts, require_not_future
from frostline.validation import (
    optional_text,
    require_int_range,
    require_text,
)

_MAX_ERROR_MILLI = 20_000


def _error_milli(value: int, *, field: str) -> int:
    return require_int_range(
        value, field=field, minimum=-_MAX_ERROR_MILLI, maximum=_MAX_ERROR_MILLI
    )


def _tolerance_and_interval(
    sensor_code: str,
    plan: sqlite3.Row | None,
    *,
    tolerance_milli: int | None,
    interval_days: int | None,
) -> tuple[int, int]:
    """Stated values win; otherwise the stored active plan supplies them.

    With no active plan an unstated value has no source, so the
    certificate is refused rather than judged against an invented
    tolerance or scheduled on an invented interval.
    """
    if tolerance_milli is not None:
        tolerance = _tolerance(tolerance_milli)
    elif plan is not None:
        tolerance = int(plan["tolerance_milli"])
    else:
        raise ValidationError(
            f"sensor {sensor_code} has no active calibration plan, so state "
            "the tolerance from the manufacturer guidance or the site HACCP "
            "plan, or set a plan first; no default tolerance is assumed"
        )
    if interval_days is not None:
        interval = require_int_range(interval_days, field="interval days", minimum=1, maximum=3650)
    elif plan is not None:
        interval = int(plan["interval_days"])
    else:
        raise ValidationError(
            f"sensor {sensor_code} has no active calibration plan, so state "
            "the interval in days from the manufacturer guidance or the site "
            "HACCP plan, or set a plan first; no default interval is assumed"
        )
    return tolerance, interval


def record_calibration(
    conn: sqlite3.Connection,
    sensor_code: str,
    *,
    certificate_ref: str,
    as_found_milli: int,
    as_left_milli: int,
    calibrated_at: str | None = None,
    tolerance_milli: int | None = None,
    interval_days: int | None = None,
    provider: str = "",
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Record a calibration certificate and refresh the sensor summary.

    Tolerance and interval come from the sensor's stored active
    plan when one exists, unless the operator states them for this
    certificate. With no active plan both must be stated, from the
    manufacturer guidance or the site HACCP plan; neither value is
    invented, and a refusal writes nothing. The result is derived,
    never asserted: within tolerance as found is a pass, brought
    within tolerance is adjusted, and still outside is a fail that
    marks the sensor faulty.
    """
    require_mapping_schema(conn)
    clean_ref = require_text(certificate_ref, field="certificate reference", max_length=100)
    found = _error_milli(as_found_milli, field="as-found error")
    left = _error_milli(as_left_milli, field="as-left error")
    if calibrated_at is not None and not isinstance(calibrated_at, str):
        raise ValidationError("calibrated at must be an ISO timestamp")
    calibrated_text = (
        require_not_future(calibrated_at, field="calibrated at")
        if calibrated_at is not None
        else now_ts()
    )
    clean_provider = optional_text(provider, field="provider", max_length=200)
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        sensor = sensor_row(conn, sensor_code)
        if sensor["status"] == "retired":
            raise StateError(f"sensor {sensor['code']} is retired and cannot be calibrated")
        plan = conn.execute(
            "SELECT * FROM sensor_calibration_plans WHERE sensor_id = ? AND active = 1",
            (sensor["id"],),
        ).fetchone()
        tolerance, interval = _tolerance_and_interval(
            str(sensor["code"]),
            plan,
            tolerance_milli=tolerance_milli,
            interval_days=interval_days,
        )
        existing = conn.execute(
            "SELECT id FROM sensor_calibrations WHERE sensor_id = ? AND certificate_ref = ?",
            (sensor["id"], clean_ref),
        ).fetchone()
        if existing is not None:
            raise ConflictError(
                f"certificate {clean_ref} already recorded for sensor {sensor['code']}"
            )
        if abs(left) > tolerance:
            result = "fail"
        elif abs(found) > tolerance:
            result = "adjusted"
        else:
            result = "pass"
        try:
            due_text = format_ts(parse_ts(calibrated_text) + timedelta(days=interval))
        except OverflowError:
            raise ValidationError("calibration due date is beyond the calendar") from None
        latest = conn.execute(
            "SELECT MAX(calibrated_at) AS latest FROM sensor_calibrations WHERE sensor_id = ?",
            (sensor["id"],),
        ).fetchone()
        is_latest = (
            latest is None or not latest["latest"] or calibrated_text >= str(latest["latest"])
        )
        cursor = conn.execute(
            "INSERT INTO sensor_calibrations (sensor_id, certificate_ref, calibrated_at, "
            "due_at, interval_days, as_found_milli, as_left_milli, tolerance_milli, "
            "result, provider, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sensor["id"],
                clean_ref,
                calibrated_text,
                due_text,
                interval,
                found,
                left,
                tolerance,
                result,
                clean_provider,
                clean_note,
                now_ts(),
            ),
        )
        # An older certificate recorded late joins the ledger (drift
        # still sees it) but must not rewind the sensor summary or
        # fault the probe behind a newer visit.
        if is_latest:
            conn.execute(
                "UPDATE sensors SET last_calibrated_at = ?, calibration_due_at = ? WHERE id = ?",
                (calibrated_text, due_text, sensor["id"]),
            )
        if result == "fail" and is_latest and sensor["status"] == "active":
            conn.execute("UPDATE sensors SET status = 'faulty' WHERE id = ?", (sensor["id"],))
        _audit(
            conn,
            actor,
            "record",
            str(sensor["code"]),
            {
                "certificate_ref": clean_ref,
                "result": result,
                "as_found_milli": found,
                "as_left_milli": left,
                "due_at": due_text,
            },
        )
        calibration_id = int(cursor.lastrowid or 0)
    return get_calibration(conn, calibration_id)


# Certificate ledger reads live in mapping_calibration_ledger (split
# for size); re-exported here so callers see one calibration module.
from frostline.mapping_calibration_ledger import calibration_dict as calibration_dict  # noqa: E402, PLC0414
from frostline.mapping_calibration_ledger import get_calibration as get_calibration  # noqa: E402, PLC0414
from frostline.mapping_calibration_ledger import list_calibrations as list_calibrations  # noqa: E402, PLC0414

# Calibration plans live in mapping_calibration_plans (split for
# size); re-exported here so callers see one calibration module.
# Load-bearing: record_calibration above reads _audit and _tolerance
# back at call time, so this import must stay at the bottom and run
# before this module finishes loading.
from frostline.mapping_calibration_plans import _MAX_TOLERANCE_MILLI as _MAX_TOLERANCE_MILLI  # noqa: E402, PLC0414
from frostline.mapping_calibration_plans import _audit as _audit  # noqa: E402, PLC0414
from frostline.mapping_calibration_plans import _tolerance as _tolerance  # noqa: E402, PLC0414
from frostline.mapping_calibration_plans import get_calibration_plan as get_calibration_plan  # noqa: E402, PLC0414
from frostline.mapping_calibration_plans import set_calibration_plan as set_calibration_plan  # noqa: E402, PLC0414
