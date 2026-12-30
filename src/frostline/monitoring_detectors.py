"""Sensor-health detectors: stuck, silent, noisy, and drift findings.

Split from :mod:`frostline.monitoring_health`, which keeps the
sensor scope, window grouping, and :func:`sensor_health` orchestration
and re-exports these detectors so callers see one health module.

Each detector returns a finding carrying the numbers that triggered
it, or ``None`` when the series stays within its thresholds.
"""

from __future__ import annotations

import sqlite3
import statistics
from datetime import datetime
from typing import Any

from frostline.monitoring import Record
from frostline.timeutil import format_ts, minutes_between, parse_ts
from frostline.validation import format_temp


def _finding(
    sensor: sqlite3.Row, check: str, severity: str, message: str, **evidence: Any
) -> Record:
    return {
        "sensor_code": str(sensor["code"]),
        "chamber_code": str(sensor["chamber_code"]),
        "sensor_status": str(sensor["status"]),
        "check": check,
        "severity": severity,
        "message": message,
        "evidence": evidence,
    }


def _stuck_finding(
    sensor: sqlite3.Row,
    series: list[tuple[datetime, int]],
    *,
    min_readings: int,
    min_minutes: int,
) -> Record | None:
    best: tuple[int, int, datetime, datetime] | None = None  # count, temp, first, last
    run_start = 0
    for index in range(1, len(series) + 1):
        if index == len(series) or series[index][1] != series[run_start][1]:
            count = index - run_start
            if best is None or count > best[0]:
                best = (count, series[run_start][1], series[run_start][0], series[index - 1][0])
            run_start = index
    if best is None:
        return None
    count, temp, first, last = best
    span = minutes_between(first, last)
    if count < min_readings or span < min_minutes:
        return None
    return _finding(
        sensor,
        "stuck",
        "warning",
        f"reported exactly {format_temp(temp)} for {count} readings over {span} minutes",
        temp_milli=temp,
        temp=format_temp(temp),
        run_readings=count,
        run_minutes=span,
        run_started_at=format_ts(first),
        run_ended_at=format_ts(last),
    )


def _silent_finding(
    conn: sqlite3.Connection,
    sensor: sqlite3.Row,
    series: list[tuple[datetime, int]],
    *,
    end: datetime,
    silent_minutes: int,
) -> Record | None:
    if series:
        last_at: datetime | None = series[-1][0]
    else:
        row = conn.execute(
            "SELECT MAX(recorded_at) AS latest FROM readings WHERE sensor_id = ?",
            (int(sensor["id"]),),
        ).fetchone()
        last_at = parse_ts(str(row["latest"])) if row is not None and row["latest"] else None
    if last_at is None:
        return _finding(
            sensor,
            "silent",
            "critical",
            "has never reported a reading",
            last_reading_at=None,
            silent_minutes=None,
        )
    silent_for = minutes_between(last_at, end)
    if silent_for <= silent_minutes:
        return None
    return _finding(
        sensor,
        "silent",
        "critical" if silent_for > 4 * silent_minutes else "warning",
        f"no reading for {silent_for} minutes (threshold {silent_minutes})",
        last_reading_at=format_ts(last_at),
        silent_minutes=silent_for,
    )


def _noisy_finding(
    sensor: sqlite3.Row,
    series: list[tuple[datetime, int]],
    *,
    min_readings: int,
    stddev_threshold_milli: int,
    jump_threshold_milli: int,
) -> Record | None:
    if len(series) < min_readings:
        return None
    temps = [temp for _, temp in series]
    stddev = round(statistics.pstdev(temps))
    jumps = [
        abs(temps[index] - temps[index - 1])
        for index in range(1, len(temps))
        if abs(temps[index] - temps[index - 1]) >= jump_threshold_milli
    ]
    if stddev < stddev_threshold_milli and not jumps:
        return None
    return _finding(
        sensor,
        "noisy",
        "warning",
        f"stddev {format_temp(stddev)} with {len(jumps)} jumps of at least "
        f"{format_temp(jump_threshold_milli)} between consecutive readings",
        reading_count=len(temps),
        stddev_milli=stddev,
        jump_count=len(jumps),
        max_jump_milli=max(jumps) if jumps else 0,
        min_milli=min(temps),
        max_milli=max(temps),
    )


def _drift_findings(
    sensors: list[sqlite3.Row],
    grouped: dict[int, list[tuple[datetime, int]]],
    *,
    min_readings: int,
    threshold_milli: int,
) -> list[Record]:
    """Flag sensors whose mean sits far from their chamber median.

    The reference is the median of all qualifying sensor means in the
    chamber (including the sensor itself), which needs at least three
    qualifying sensors: with only two, there is no way to tell which
    of the pair is drifting, so no finding is made. A median of the
    *other* sensors would flag the agreeing sensors too whenever one
    sensor drifts, because the midpoint of two peers is dragged along.
    """
    means: dict[int, float] = {}
    for sensor in sensors:
        series = grouped.get(int(sensor["id"]), [])
        if len(series) >= min_readings:
            means[int(sensor["id"])] = statistics.fmean(temp for _, temp in series)
    findings: list[Record] = []
    for sensor in sensors:
        sensor_id = int(sensor["id"])
        if sensor_id not in means:
            continue
        chamber_means = [
            means[int(other["id"])]
            for other in sensors
            if int(other["chamber_id"]) == int(sensor["chamber_id"]) and int(other["id"]) in means
        ]
        if len(chamber_means) < 3:
            continue
        peer_median = statistics.median(chamber_means)
        offset = round(means[sensor_id] - peer_median)
        if abs(offset) < threshold_milli:
            continue
        findings.append(
            _finding(
                sensor,
                "drift",
                "warning",
                f"mean {format_temp(round(means[sensor_id]))} sits {format_temp(offset)} "
                f"from the chamber median {format_temp(round(peer_median))}",
                sensor_mean_milli=round(means[sensor_id]),
                chamber_median_milli=round(peer_median),
                offset_milli=offset,
                peer_count=len(chamber_means) - 1,
                reading_count=len(grouped.get(sensor_id, [])),
            )
        )
    return findings
