"""Calibration programme reports.

Calibration reports read the certificate ledger: who is overdue
against their plan, and how far each sensor drifts between visits.
Split out of :mod:`frostline.mapping_reports` (which owns study
analysis); the public functions are re-exported from there, so
callers may import them from either module.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from frostline.chambers_common import Record
from frostline.errors import ValidationError
from frostline.mapping import calibration_dict
from frostline.mapping_schema import require_mapping_schema
from frostline.timeutil import now_ts, parse_ts
from frostline.validation import require_code, require_int_range


def calibration_overdue(
    conn: sqlite3.Connection,
    *,
    within_days: int = 30,
    as_of: str | None = None,
) -> Record:
    """Sensors due or overdue for calibration, most urgent first.

    A sensor with no due date on record is reported as due now
    (``never_calibrated``): unknown calibration is itself a
    finding. The plan, when one exists, travels with the row so
    the operator sees the interval and provider expected.
    """
    require_mapping_schema(conn)
    window = require_int_range(within_days, field="within days", minimum=0, maximum=3650)
    if as_of is not None and not isinstance(as_of, str):
        raise ValidationError("as of must be an ISO timestamp")
    as_of_moment = parse_ts(as_of, field="as of") if as_of is not None else parse_ts(now_ts())
    horizon = as_of_moment + timedelta(days=window)
    rows = conn.execute(
        "SELECT s.code AS sensor_code, s.status, s.last_calibrated_at, "
        "s.calibration_due_at, c.code AS chamber_code, "
        "p.interval_days, p.tolerance_milli, p.provider, p.active AS plan_active "
        "FROM sensors s JOIN chambers c ON c.id = s.chamber_id "
        "LEFT JOIN sensor_calibration_plans p ON p.sensor_id = s.id "
        "WHERE s.status != 'retired' ORDER BY s.code"
    ).fetchall()
    due: list[Record] = []
    for row in rows:
        due_text = str(row["calibration_due_at"])
        entry: Record = {
            "sensor_code": str(row["sensor_code"]),
            "chamber_code": str(row["chamber_code"]),
            "status": str(row["status"]),
            "last_calibrated_at": str(row["last_calibrated_at"]),
            "calibration_due_at": due_text,
            "interval_days": row["interval_days"],
            "provider": str(row["provider"] or ""),
            "plan_active": bool(row["plan_active"]) if row["plan_active"] is not None else None,
        }
        if not due_text:
            entry.update(never_calibrated=True, overdue=True, days_until_due=None)
            due.append(entry)
            continue
        due_moment = parse_ts(due_text)
        if due_moment > horizon:
            continue
        entry.update(
            never_calibrated=False,
            overdue=due_moment < as_of_moment,
            days_until_due=(due_moment.date() - as_of_moment.date()).days,
        )
        due.append(entry)
    due.sort(key=lambda e: (e["days_until_due"] is not None, e["days_until_due"] or 0))
    return {
        "as_of": as_of or now_ts(),
        "within_days": window,
        "due": due,
        "due_count": len(due),
        "overdue_count": sum(1 for entry in due if entry["overdue"]),
        "never_calibrated_count": sum(1 for entry in due if entry["never_calibrated"]),
    }


def drift_report(conn: sqlite3.Connection, *, sensor_code: str | None = None) -> Record:
    """Per-sensor drift between consecutive certificates.

    Drift for a visit is its as-found error minus the previous
    visit's as-left error: how far the probe wandered while it was
    trusted. Sensors with fewer than two certificates report their
    latest error with drift unknown rather than invented.
    """
    require_mapping_schema(conn)
    clause = ""
    params: list[object] = []
    if sensor_code is not None:
        clause = "WHERE s.code = ?"
        params.append(require_code(sensor_code, field="sensor code"))
    rows = conn.execute(
        "SELECT k.*, s.code AS sensor_code, c.code AS chamber_code "  # noqa: S608
        "FROM sensor_calibrations k JOIN sensors s ON s.id = k.sensor_id "
        f"JOIN chambers c ON c.id = s.chamber_id {clause} "
        "ORDER BY s.code, k.calibrated_at, k.id",
        params,
    ).fetchall()
    by_sensor: dict[str, list[Record]] = {}
    for row in rows:
        by_sensor.setdefault(str(row["sensor_code"]), []).append(calibration_dict(row))
    sensors: list[Record] = []
    for code in sorted(by_sensor):
        certificates = by_sensor[code]
        drifts = [
            int(certificates[i]["as_found_milli"]) - int(certificates[i - 1]["as_left_milli"])
            for i in range(1, len(certificates))
        ]
        latest = certificates[-1]
        sensors.append(
            {
                "sensor_code": code,
                "chamber_code": str(latest["chamber_code"]),
                "certificates": len(certificates),
                "latest_result": str(latest["result"]),
                "latest_calibrated_at": str(latest["calibrated_at"]),
                "due_at": str(latest["due_at"]),
                "latest_as_left_milli": int(latest["as_left_milli"]),
                "latest_drift_milli": drifts[-1] if drifts else None,
                "max_abs_drift_milli": max((abs(d) for d in drifts), default=None),
                "fails": sum(1 for cert in certificates if cert["result"] == "fail"),
                "adjusted": sum(1 for cert in certificates if cert["result"] == "adjusted"),
            }
        )
    return {"sensors": sensors, "sensor_count": len(sensors)}
