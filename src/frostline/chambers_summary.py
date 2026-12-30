"""Chamber operational summary.

Split from ``chambers`` (chamber creation, listing, and updates),
which re-exports :func:`chamber_summary` so existing callers are
unchanged.
"""

from __future__ import annotations

import sqlite3

from frostline.chambers_common import Record, chamber_dict, chamber_row
from frostline.validation import format_temp

__all__ = [
    "chamber_summary",
]


def chamber_summary(conn: sqlite3.Connection, code: str) -> Record:
    """Operational snapshot: sensors, latest readings, open excursions.

    ``in_range`` reflects the latest reading of each active sensor:
    ``False`` if any is outside the band, ``True`` if at least one
    active sensor has reported and all are inside, and ``None`` when
    no active sensor has reported yet.
    """
    chamber = chamber_row(conn, code)
    summary = chamber_dict(chamber)
    sensors = conn.execute(
        "SELECT * FROM sensors WHERE chamber_id = ? ORDER BY code", (chamber["id"],)
    ).fetchall()
    latest: list[Record] = []
    active_in_range: list[bool] = []
    for sensor in sensors:
        reading = conn.execute(
            "SELECT * FROM readings WHERE sensor_id = ? ORDER BY recorded_at DESC, id DESC LIMIT 1",
            (sensor["id"],),
        ).fetchone()
        entry: Record = {
            "sensor_code": sensor["code"],
            "sensor_status": sensor["status"],
            "latest_temp_milli": None,
            "latest_temp": None,
            "latest_recorded_at": None,
            "in_range": None,
        }
        if reading is not None:
            temp = int(reading["temp_milli"])
            inside = int(chamber["temp_min_milli"]) <= temp <= int(chamber["temp_max_milli"])
            entry["latest_temp_milli"] = temp
            entry["latest_temp"] = format_temp(temp)
            entry["latest_recorded_at"] = reading["recorded_at"]
            entry["in_range"] = inside
            if sensor["status"] == "active":
                active_in_range.append(inside)
        latest.append(entry)
    counts = conn.execute(
        "SELECT status, COUNT(*) AS n FROM excursions WHERE chamber_id = ? GROUP BY status",
        (chamber["id"],),
    ).fetchall()
    by_status = {str(row["status"]): int(row["n"]) for row in counts}
    summary["sensor_count"] = len(sensors)
    summary["active_sensor_count"] = sum(1 for s in sensors if s["status"] == "active")
    summary["open_excursion_count"] = by_status.get("open", 0)
    summary["acknowledged_excursion_count"] = by_status.get("acknowledged", 0)
    summary["unresolved_excursion_count"] = by_status.get("open", 0) + by_status.get(
        "acknowledged", 0
    )
    summary["latest_readings"] = latest
    summary["in_range"] = all(active_in_range) if active_in_range else None
    return summary
