"""Operator alert rules evaluated against current sensor state.

A rule names a chamber (by code or kind, or all chambers), a
deviation threshold beyond the band, how long the breach must have
been sustained, an optional severity floor, and a direction.
Evaluation walks each sensor's readings backwards from its latest to
measure the current sustained breach, so a single spiked reading does
not page anyone unless the rule says it should. The sustained
duration is measured between the first reading of the breach run and
the latest reading, never claiming knowledge past the last evidence.

Rules are validated strictly: unknown keys, wrong types, and
duplicate names are rejected, because a silently ignored typo in an
alert rule is a missed incident. Sensors with no reading at or before
the evaluation moment cannot fire; silence is the sensor-health
report's job, not an alert rule's. For the same reason an alert only
fires on fresh evidence: the latest reading must be no older than
the rule's sustained window (at least an hour), so a sensor that
went silent mid-breach days ago does not page anyone today. Faulty
sensors and decommissioned chambers never fire; their readings are
not evidence an operator should act on.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.errors import ValidationError
from frostline.monitoring import Record, deviation_severity, severity_rank
from frostline.timeutil import format_ts, minutes_between, parse_ts, utcnow
from frostline.validation import format_temp


def _breach_run(
    series: list[tuple[datetime, int]],
    *,
    band_min: int,
    band_max: int,
    threshold_milli: int,
    direction: str,
) -> tuple[int, str, datetime, int] | None:
    """Current sustained breach ending at the latest reading, if any.

    Returns (deviation_milli, direction, breach_start, reading_count).
    The run walks backwards while every reading breaches by at least
    the threshold in a consistent direction; one in-band or opposite
    reading ends it.
    """
    if not series:
        return None

    def breach(temp: int) -> tuple[int, str] | None:
        if temp > band_max and direction in ("above", "any"):
            return temp - band_max, "above"
        if temp < band_min and direction in ("below", "any"):
            return band_min - temp, "below"
        return None

    latest = breach(series[-1][1])
    if latest is None or latest[0] < threshold_milli:
        return None
    run_direction = latest[1]
    start_index = len(series) - 1
    while start_index > 0:
        previous = breach(series[start_index - 1][1])
        if previous is None or previous[1] != run_direction or previous[0] < threshold_milli:
            break
        start_index -= 1
    return latest[0], run_direction, series[start_index][0], len(series) - start_index


def _sensor_alert(
    conn: sqlite3.Connection,
    rule: Record,
    sensor: sqlite3.Row,
    series: list[tuple[datetime, int]],
    *,
    moment: datetime,
) -> Record | None:
    if not series:
        return None
    freshness_minutes = max(int(rule["sustained_minutes"]), 60)
    if minutes_between(series[-1][0], moment) > freshness_minutes:
        return None
    run = _breach_run(
        series,
        band_min=int(sensor["band_min_milli"]),
        band_max=int(sensor["band_max_milli"]),
        threshold_milli=int(rule["deviation_milli"]),
        direction=str(rule["direction"]),
    )
    if run is None:
        return None
    deviation, direction, breach_start, run_readings = run
    observed = minutes_between(breach_start, series[-1][0])
    if observed < int(rule["sustained_minutes"]):
        return None
    minor_limit = sensor["severity_minor_limit_milli"]
    major_limit = sensor["severity_major_limit_milli"]
    if minor_limit is None or major_limit is None:
        # No operator-stated grading for this chamber: the alert
        # still fires on the breach, honestly ungraded, and a
        # severity floor cannot be judged against invented limits.
        severity = "ungraded"
    else:
        severity = deviation_severity(
            deviation,
            minor_limit_milli=int(minor_limit),
            major_limit_milli=int(major_limit),
        )
        if rule["severity_floor"] is not None and severity_rank(severity) < severity_rank(
            str(rule["severity_floor"])
        ):
            return None
    open_row = conn.execute(
        "SELECT id FROM excursions WHERE sensor_id = ? AND status != 'resolved' "
        "AND ended_at = '' ORDER BY started_at DESC LIMIT 1",
        (int(sensor["id"]),),
    ).fetchone()
    return {
        "rule": rule["name"],
        "chamber_code": str(sensor["chamber_code"]),
        "sensor_code": str(sensor["code"]),
        "direction": direction,
        "severity": severity,
        "current_temp_milli": series[-1][1],
        "current_temp": format_temp(series[-1][1]),
        "deviation_milli": deviation,
        "deviation": format_temp(deviation),
        "breach_started_at": format_ts(breach_start),
        "latest_reading_at": format_ts(series[-1][0]),
        "sustained_minutes_observed": observed,
        "breach_readings": run_readings,
        "open_excursion_id": int(open_row["id"]) if open_row is not None else None,
    }


def evaluate_alerts(
    conn: sqlite3.Connection,
    rules: Any,
    *,
    at: str | None = None,
) -> Record:
    """Evaluate alert rules against each sensor's latest readings."""
    normalized = validate_alert_rules(rules)
    moment = parse_ts(at, field="at") if at else utcnow()
    known_codes = {
        str(row["code"]) for row in conn.execute("SELECT code FROM chambers ORDER BY code")
    }
    sensors = list(
        conn.execute(
            "SELECT s.*, c.code AS chamber_code, c.kind AS chamber_kind, "
            "c.temp_min_milli AS band_min_milli, c.temp_max_milli AS band_max_milli, "
            "c.severity_minor_limit_milli, c.severity_major_limit_milli "
            "FROM sensors s JOIN chambers c ON c.id = s.chamber_id "
            "WHERE s.status = 'active' AND c.status != 'decommissioned' "
            "ORDER BY c.code, s.code"
        )
    )
    series_by_sensor: dict[int, list[tuple[datetime, int]]] = {}
    for row in conn.execute(
        "SELECT sensor_id, recorded_at, temp_milli FROM readings "
        "WHERE recorded_at <= ? ORDER BY sensor_id, recorded_at, id",
        (format_ts(moment),),
    ):
        series_by_sensor.setdefault(int(row["sensor_id"]), []).append(
            (parse_ts(str(row["recorded_at"])), int(row["temp_milli"]))
        )
    alerts: list[Record] = []
    for rule in normalized:
        if rule["chamber_code"] is not None and rule["chamber_code"] not in known_codes:
            raise ValidationError(
                f"alert rule {rule['name']!r} names unknown chamber {rule['chamber_code']}"
            )
        for sensor in sensors:
            if rule["chamber_code"] is not None and sensor["chamber_code"] != rule["chamber_code"]:
                continue
            if rule["chamber_kind"] is not None and sensor["chamber_kind"] != rule["chamber_kind"]:
                continue
            alert = _sensor_alert(
                conn, rule, sensor, series_by_sensor.get(int(sensor["id"]), []), moment=moment
            )
            if alert is not None:
                alerts.append(alert)
    alerts.sort(key=lambda item: (item["rule"], item["chamber_code"], item["sensor_code"]))
    return {
        "at": format_ts(moment),
        "rules_evaluated": len(normalized),
        "alerts_fired": len(alerts),
        "alerts": alerts,
    }


# Rule validation and JSON loading live in monitoring_alerts_rules
# (split for size); re-exported here so callers keep one import point.
# evaluate_alerts resolves validate_alert_rules at call time, so this
# bottom import is bound before any evaluation can run.
from frostline.monitoring_alerts_rules import (  # noqa: E402,F401
    _DIRECTIONS,
    _RULE_KEYS,
    _optional_choice,
    _validate_rule,
    load_alert_rules_json,
    validate_alert_rules,
)

__all__ = ["evaluate_alerts", "load_alert_rules_json", "validate_alert_rules"]
