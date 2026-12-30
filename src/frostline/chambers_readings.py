"""Reading queries: listing and temperature-history aggregates.

Split out of :mod:`frostline.chambers_monitoring`, which keeps the
write path (recording readings and driving excursion state) and
re-exports these queries so callers keep one entry point.
"""

from __future__ import annotations

import sqlite3

from frostline.chambers_common import (
    Record,
    chamber_row,
    page,
    reading_dict,
    sensor_row,
)
from frostline.errors import StateError, ValidationError
from frostline.timeutil import normalize_ts
from frostline.validation import format_temp, where_clause

READING_SELECT = (
    "SELECT r.*, s.code AS sensor_code, c.code AS chamber_code, "
    "c.temp_min_milli AS band_min_milli, c.temp_max_milli AS band_max_milli "
    "FROM readings r JOIN sensors s ON s.id = r.sensor_id "
    "JOIN chambers c ON c.id = s.chamber_id"
)


def reading_result(
    conn: sqlite3.Connection,
    reading_id: int,
    *,
    duplicate: bool,
    excursion_id: int | None,
    excursion_action: str,
) -> Record:
    """One reading as recorded, with its excursion outcome attached."""
    row = conn.execute(f"{READING_SELECT} WHERE r.id = ?", (reading_id,)).fetchone()
    if row is None:  # pragma: no cover - just inserted or just found
        raise StateError(f"reading {reading_id} vanished")
    result = reading_dict(row)
    result.pop("band_min_milli", None)
    result.pop("band_max_milli", None)
    result["duplicate"] = duplicate
    result["excursion_id"] = excursion_id
    result["excursion_action"] = excursion_action
    return result


def list_readings(
    conn: sqlite3.Connection,
    *,
    sensor_code: str | None = None,
    chamber_code: str | None = None,
    since: str | None = None,
    until: str | None = None,
    out_of_range_only: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> list[Record]:
    """Readings newest first, optionally scoped to a sensor or chamber.

    ``in_range`` and the out-of-range filter use the chamber's current
    band, since bands are configuration, not history.
    """
    clauses: list[str] = []
    params: list[object] = []
    if sensor_code is not None:
        sensor = sensor_row(conn, sensor_code)
        clauses.append("r.sensor_id = ?")
        params.append(int(sensor["id"]))
    if chamber_code is not None:
        chamber = chamber_row(conn, chamber_code)
        clauses.append("s.chamber_id = ?")
        params.append(int(chamber["id"]))
    if since is not None:
        clauses.append("r.recorded_at >= ?")
        params.append(normalize_ts(since, field="since"))
    if until is not None:
        clauses.append("r.recorded_at <= ?")
        params.append(normalize_ts(until, field="until"))
    if out_of_range_only:
        clauses.append("(r.temp_milli < c.temp_min_milli OR r.temp_milli > c.temp_max_milli)")
    where = where_clause(clauses)
    page_limit, page_offset = page(limit, offset)
    rows = conn.execute(
        f"{READING_SELECT} {where} ORDER BY r.recorded_at DESC, r.id DESC LIMIT ? OFFSET ?",
        [*params, page_limit, page_offset],
    ).fetchall()
    results: list[Record] = []
    for row in rows:
        record = reading_dict(row)
        record.pop("band_min_milli", None)
        record.pop("band_max_milli", None)
        results.append(record)
    return results


def temperature_history(
    conn: sqlite3.Connection,
    *,
    sensor_code: str | None = None,
    chamber_code: str | None = None,
    since: str | None = None,
    until: str | None = None,
) -> Record:
    """Aggregate statistics for one sensor or one chamber over a window."""
    if (sensor_code is None) == (chamber_code is None):
        raise ValidationError("pass exactly one of sensor_code or chamber_code")
    if sensor_code is not None:
        sensor = sensor_row(conn, sensor_code)
        chamber = conn.execute(
            "SELECT * FROM chambers WHERE id = ?", (sensor["chamber_id"],)
        ).fetchone()
        scope, code = "sensor", str(sensor["code"])
        scope_clause, scope_param = "r.sensor_id = ?", int(sensor["id"])
    else:
        chamber = chamber_row(conn, str(chamber_code))
        scope, code = "chamber", str(chamber["code"])
        scope_clause, scope_param = "s.chamber_id = ?", int(chamber["id"])
    if chamber is None:  # pragma: no cover - foreign key guarantees the row
        raise StateError("scope has no chamber")
    clauses = [scope_clause]
    params: list[object] = [scope_param]
    since_text = normalize_ts(since, field="since") if since else ""
    until_text = normalize_ts(until, field="until") if until else ""
    if since_text and until_text and until_text < since_text:
        raise ValidationError(f"until {until_text} is before since {since_text}")
    if since_text:
        clauses.append("r.recorded_at >= ?")
        params.append(since_text)
    if until_text:
        clauses.append("r.recorded_at <= ?")
        params.append(until_text)
    rows = conn.execute(
        f"{READING_SELECT} WHERE {' AND '.join(clauses)} ORDER BY r.recorded_at, r.id",
        params,
    ).fetchall()
    band_min, band_max = int(chamber["temp_min_milli"]), int(chamber["temp_max_milli"])
    temps = [int(row["temp_milli"]) for row in rows]
    out_of_range = sum(1 for temp in temps if temp < band_min or temp > band_max)
    average = round(sum(temps) / len(temps)) if temps else None
    return {
        "scope": scope,
        "code": code,
        "chamber_code": str(chamber["code"]),
        "since": since_text,
        "until": until_text,
        "band_min_milli": band_min,
        "band_max_milli": band_max,
        "band_min": format_temp(band_min),
        "band_max": format_temp(band_max),
        "reading_count": len(temps),
        "in_range_count": len(temps) - out_of_range,
        "out_of_range_count": out_of_range,
        "min_milli": min(temps) if temps else None,
        "max_milli": max(temps) if temps else None,
        "average_milli": average,
        "min_temp": format_temp(min(temps)) if temps else None,
        "max_temp": format_temp(max(temps)) if temps else None,
        "average_temp": format_temp(average) if average is not None else None,
        "first_recorded_at": str(rows[0]["recorded_at"]) if rows else None,
        "last_recorded_at": str(rows[-1]["recorded_at"]) if rows else None,
    }
