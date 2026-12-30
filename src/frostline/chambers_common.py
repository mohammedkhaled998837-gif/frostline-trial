"""Shared constants and row helpers for the chamber modules.

Chambers, sensors, readings, and excursions are split across
:mod:`frostline.chambers`, :mod:`frostline.chambers_sensors`,
:mod:`frostline.chambers_monitoring`, and
:mod:`frostline.chambers_excursions`. This module holds what they all
need: the allowed value sets, severity grading, band validation, and
the row-to-record presentation helpers, so no module has to import a
sibling just to share a constant.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import NotFoundError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import minutes_between, now_ts, parse_ts
from frostline.validation import (
    add_filter,
    format_temp,
    require_code,
    require_non_negative_int,
    require_positive_int,
    require_temp_milli,
)

CHAMBER_KINDS = ("chiller", "freezer", "blast", "ambient")
CHAMBER_STATUSES = ("active", "maintenance", "decommissioned")
SENSOR_STATUSES = ("active", "faulty", "retired")
READING_SOURCES = ("manual", "import", "probe")
EXCURSION_STATUSES = ("open", "acknowledged", "resolved")
SEVERITIES = ("minor", "major", "critical")
# An excursion in a chamber whose operator has not stated grading
# thresholds is ungraded: recorded and escalated as an incident, but
# never silently graded by built-in limits no standard sets.
UNGRADED = "ungraded"
EXCURSION_SEVERITIES = (*SEVERITIES, UNGRADED)

Record = dict[str, Any]


def chamber_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    normalized = require_code(code, field="chamber code")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM chambers WHERE code = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("chamber", normalized)
    return row


def chamber_filter(
    conn: sqlite3.Connection,
    clauses: list[str] | None = None,
    params: list[object] | None = None,
    chamber_code: str | None = None,
    *,
    column: str = "chamber_id",
) -> tuple[list[str], list[object]]:
    """Append the chamber clause when given, returning the pair.

    Chamber-first lists start from the return instead of spelling
    the empty pair; the chamber resolves before later filters.
    """
    clauses = [] if clauses is None else clauses
    params = [] if params is None else params
    add_filter(
        clauses,
        params,
        f"{column} = ?",
        int(chamber_row(conn, chamber_code)["id"]) if chamber_code is not None else None,
    )
    return clauses, params


def sensor_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    normalized = require_code(code, field="sensor code")
    row: sqlite3.Row | None = conn.execute(
        "SELECT s.*, c.code AS chamber_code FROM sensors s "
        "JOIN chambers c ON c.id = s.chamber_id WHERE s.code = ?",
        (normalized,),
    ).fetchone()
    if row is None:
        raise NotFoundError("sensor", normalized)
    return row


def excursion_row(conn: sqlite3.Connection, excursion_id: int) -> sqlite3.Row:
    require_positive_int(excursion_id, field="excursion id")
    row: sqlite3.Row | None = conn.execute(
        "SELECT e.*, c.code AS chamber_code, s.code AS sensor_code, "
        "c.temp_min_milli AS band_min_milli, c.temp_max_milli AS band_max_milli "
        "FROM excursions e JOIN chambers c ON c.id = e.chamber_id "
        "JOIN sensors s ON s.id = e.sensor_id WHERE e.id = ?",
        (excursion_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError("excursion", excursion_id)
    return row


def chamber_dict(row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    record["temp_min"] = format_temp(int(row["temp_min_milli"]))
    record["temp_max"] = format_temp(int(row["temp_max_milli"]))
    record["target_temp"] = format_temp(int(row["target_milli"]))
    record["severity_grading_configured"] = grading_thresholds(row) is not None
    return record


def grading_thresholds(
    row: sqlite3.Row,
) -> tuple[int, int, int] | None:
    """The chamber's operator-stated grading thresholds, or None.

    Returns ``(minor_limit_milli, major_limit_milli,
    sustained_minutes)`` when the operator has stated all three for
    this chamber; None means grading was never configured, so
    excursions stay ungraded instead of being judged by invented
    limits.
    """
    keys = row.keys()
    minor = row["severity_minor_limit_milli"] if "severity_minor_limit_milli" in keys else None
    major = row["severity_major_limit_milli"] if "severity_major_limit_milli" in keys else None
    sustained = row["severity_sustained_minutes"] if "severity_sustained_minutes" in keys else None
    if minor is None or major is None or sustained is None:
        return None
    return int(minor), int(major), int(sustained)


def validate_grading(
    minor_limit_milli: int | None,
    major_limit_milli: int | None,
    sustained_minutes: int | None,
) -> tuple[int, int, int] | None:
    """Validate operator-stated grading thresholds: all three or none."""
    if minor_limit_milli is None and major_limit_milli is None and sustained_minutes is None:
        return None
    if minor_limit_milli is None or major_limit_milli is None or sustained_minutes is None:
        raise ValidationError(
            "severity grading needs all three operator choices together: "
            "severity_minor_limit_milli, severity_major_limit_milli, and "
            "severity_sustained_minutes; state all three from the site "
            "policy or none"
        )
    minor = require_positive_int(minor_limit_milli, field="severity minor limit")
    major = require_positive_int(major_limit_milli, field="severity major limit")
    sustained = require_positive_int(sustained_minutes, field="severity sustained minutes")
    if major <= minor:
        raise ValidationError(
            "severity grading major limit must exceed the minor limit; "
            f"got minor {format_temp(minor)} and major {format_temp(major)}"
        )
    return minor, major, sustained


def sensor_dict(row: sqlite3.Row) -> Record:
    return row_to_dict(row)


def reading_dict(row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    record["temp"] = format_temp(int(row["temp_milli"]))
    record["in_range"] = (
        int(row["band_min_milli"]) <= int(row["temp_milli"]) <= int(row["band_max_milli"])
    )
    return record


def _peak_deviation_milli(row: sqlite3.Row) -> int:
    if row["direction"] == "above":
        return int(row["peak_milli"]) - int(row["band_max_milli"])
    return int(row["band_min_milli"]) - int(row["peak_milli"])


def excursion_dict(row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    band_min = record.pop("band_min_milli")
    band_max = record.pop("band_max_milli")
    record["band_min"] = format_temp(int(band_min))
    record["band_max"] = format_temp(int(band_max))
    record["peak_temp"] = format_temp(int(row["peak_milli"]))
    deviation = _peak_deviation_milli(row)
    record["peak_deviation_milli"] = deviation
    record["peak_deviation"] = format_temp(deviation)
    record["ongoing"] = row["ended_at"] == ""
    end_text = str(row["ended_at"]) or now_ts()
    record["duration_minutes"] = max(
        0, minutes_between(parse_ts(str(row["started_at"])), parse_ts(end_text))
    )
    return record


def validate_band(temp_min_milli: int, temp_max_milli: int, target_milli: int) -> None:
    require_temp_milli(temp_min_milli, field="minimum temperature")
    require_temp_milli(temp_max_milli, field="maximum temperature")
    require_temp_milli(target_milli, field="target temperature")
    if temp_min_milli > temp_max_milli:
        raise ValidationError(
            f"minimum temperature {format_temp(temp_min_milli)} is above maximum "
            f"temperature {format_temp(temp_max_milli)}"
        )
    if not temp_min_milli <= target_milli <= temp_max_milli:
        raise ValidationError(
            f"target temperature {format_temp(target_milli)} must lie between the "
            f"minimum {format_temp(temp_min_milli)} and maximum {format_temp(temp_max_milli)}"
        )


def severity(
    deviation_milli: int,
    duration_minutes: int,
    *,
    minor_limit_milli: int,
    major_limit_milli: int,
    sustained_minutes: int,
) -> str:
    """Grade an excursion by the operator's stated thresholds.

    Deviation up to the minor limit is minor, up to the major limit
    is major, beyond that critical; an excursion sustained for the
    stated minutes or more escalates one grade. The limits are the
    site's own policy for this chamber: no law or standard sets them,
    so they are required arguments, never built-in values.
    """
    if deviation_milli <= minor_limit_milli:
        grade = 0
    elif deviation_milli <= major_limit_milli:
        grade = 1
    else:
        grade = 2
    if duration_minutes >= sustained_minutes:
        grade = min(grade + 1, len(SEVERITIES) - 1)
    return SEVERITIES[grade]


def grade_excursion(chamber: sqlite3.Row, deviation_milli: int, duration_minutes: int) -> str:
    """Grade with the chamber's stated thresholds, else ``ungraded``."""
    thresholds = grading_thresholds(chamber)
    if thresholds is None:
        return UNGRADED
    minor, major, sustained = thresholds
    return severity(
        deviation_milli,
        duration_minutes,
        minor_limit_milli=minor,
        major_limit_milli=major,
        sustained_minutes=sustained,
    )


def page(limit: int, offset: int) -> tuple[int, int]:
    return (
        require_positive_int(limit, field="limit"),
        require_non_negative_int(offset, field="offset"),
    )
