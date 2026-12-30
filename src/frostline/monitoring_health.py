"""Sensor health: stuck, silent, noisy, and drifting sensor detectors.

Split from :mod:`frostline.monitoring`, which keeps the shared
window/severity helpers and mean kinetic temperature and re-exports
:func:`sensor_health` and :func:`readings_by_sensor` so callers see
one monitoring module. The stuck/silent/noisy/drift detectors live
in ``monitoring_detectors`` and are re-exported here.

Sensor health checks are detectors with evidence, not verdicts. Each
finding carries the numbers that triggered it. Every threshold is a
required parameter with no default: the operator states the site
policy explicitly, because a blast freezer and a chill room do not
share a definition of "noisy", and no invented value should silently
decide that a sensor is stuck, silent, drifting, or noisy.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from frostline.monitoring import Record, chamber_filter, resolve_window, window_dict
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import require_non_negative_int, require_positive_int


def _sensors_in_scope(conn: sqlite3.Connection, chamber: sqlite3.Row | None) -> list[sqlite3.Row]:
    clauses = ["s.status != 'retired'"]
    params: list[object] = []
    if chamber is not None:
        clauses.append("s.chamber_id = ?")
        params.append(int(chamber["id"]))
    return list(
        conn.execute(
            "SELECT s.*, c.code AS chamber_code FROM sensors s "  # noqa: S608
            "JOIN chambers c ON c.id = s.chamber_id "
            f"WHERE {' AND '.join(clauses)} ORDER BY c.code, s.code",
            params,
        )
    )


def readings_by_sensor(
    conn: sqlite3.Connection, start: datetime, end: datetime
) -> dict[int, list[tuple[datetime, int]]]:
    """Readings in a window grouped by sensor, oldest first."""
    grouped: dict[int, list[tuple[datetime, int]]] = {}
    for row in conn.execute(
        "SELECT sensor_id, recorded_at, temp_milli FROM readings "
        "WHERE recorded_at >= ? AND recorded_at <= ? ORDER BY sensor_id, recorded_at, id",
        (format_ts(start), format_ts(end)),
    ):
        grouped.setdefault(int(row["sensor_id"]), []).append(
            (parse_ts(str(row["recorded_at"])), int(row["temp_milli"]))
        )
    return grouped


def sensor_health(
    conn: sqlite3.Connection,
    *,
    chamber_code: str | None = None,
    since: str | None = None,
    until: str | None = None,
    at: str | None = None,
    stuck_min_readings: int,
    stuck_min_minutes: int,
    drift_threshold_milli: int,
    drift_min_readings: int,
    silent_minutes: int,
    noisy_min_readings: int,
    noisy_stddev_milli: int,
    jump_threshold_milli: int,
) -> Record:
    """Run stuck/drift/silent/noisy detectors over a window (default 24h).

    All eight thresholds are required keyword arguments: they are the
    site's sensor-health policy, chosen by the operator for the
    chambers in question, and none has a default here. The report
    echoes them under ``thresholds`` so a finding can always be read
    against the policy that produced it. Retired sensors are
    excluded; faulty sensors are included, since a sensor already
    marked faulty still needs its evidence kept current. Findings are
    sorted critical first, then by chamber and sensor.
    """
    require_positive_int(stuck_min_readings, field="stuck minimum readings")
    require_non_negative_int(stuck_min_minutes, field="stuck minimum minutes")
    require_positive_int(drift_threshold_milli, field="drift threshold")
    require_positive_int(drift_min_readings, field="drift minimum readings")
    require_positive_int(silent_minutes, field="silent threshold minutes")
    require_positive_int(noisy_min_readings, field="noisy minimum readings")
    require_positive_int(noisy_stddev_milli, field="noisy stddev threshold")
    require_positive_int(jump_threshold_milli, field="jump threshold")
    chamber = chamber_filter(conn, chamber_code)
    start, end = resolve_window(since=since, until=until, at=at, default_hours=24)
    sensors = _sensors_in_scope(conn, chamber)
    grouped = readings_by_sensor(conn, start, end)
    findings: list[Record] = []
    for sensor in sensors:
        series = grouped.get(int(sensor["id"]), [])
        candidates = (
            _stuck_finding(
                sensor, series, min_readings=stuck_min_readings, min_minutes=stuck_min_minutes
            ),
            _silent_finding(conn, sensor, series, end=end, silent_minutes=silent_minutes),
            _noisy_finding(
                sensor,
                series,
                min_readings=noisy_min_readings,
                stddev_threshold_milli=noisy_stddev_milli,
                jump_threshold_milli=jump_threshold_milli,
            ),
        )
        findings.extend(finding for finding in candidates if finding is not None)
    findings.extend(
        _drift_findings(
            sensors, grouped, min_readings=drift_min_readings, threshold_milli=drift_threshold_milli
        )
    )
    findings.sort(
        key=lambda item: (
            0 if item["severity"] == "critical" else 1,
            item["chamber_code"],
            item["sensor_code"],
            item["check"],
        )
    )
    flagged = {str(item["sensor_code"]) for item in findings}
    return {
        "window": window_dict(start, end),
        "thresholds": {
            "stuck_min_readings": stuck_min_readings,
            "stuck_min_minutes": stuck_min_minutes,
            "drift_threshold_milli": drift_threshold_milli,
            "drift_min_readings": drift_min_readings,
            "silent_minutes": silent_minutes,
            "noisy_min_readings": noisy_min_readings,
            "noisy_stddev_milli": noisy_stddev_milli,
            "jump_threshold_milli": jump_threshold_milli,
        },
        "chamber_code": str(chamber["code"]) if chamber is not None else None,
        "sensors_checked": len(sensors),
        "sensors_flagged": len(flagged),
        "sensors_healthy": len(sensors) - len(flagged),
        "findings": findings,
    }


# Detectors live in ``monitoring_detectors`` (split for size);
# re-exported here so existing imports keep working.
from frostline.monitoring_detectors import (  # noqa: E402
    _drift_findings,
    _finding,  # noqa: F401
    _noisy_finding,
    _silent_finding,
    _stuck_finding,
)
