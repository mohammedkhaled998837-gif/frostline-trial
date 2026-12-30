"""Chamber compliance: time in band, coverage, excursions, and MKT.

Time in band uses last-value-carried-forward. A reading holds from
its timestamp until the sensor's next reading or the end of the
window, whichever comes first, but never longer than
``max_gap_minutes``. That cap is a required parameter with no
default: how long a reading may stand in for the minutes after it is
a site policy choice, not a value this module invents. Time before a
sensor's first reading in the window, and time beyond the gap cap
after a reading, is *unknown*: it is reported as coverage loss,
never silently counted as compliant or as a breach. A chamber
percentage is total in-band sensor-seconds over total known
sensor-seconds across its sensors, so a chamber with
one dead sensor and one perfect sensor does not report 100 percent
without the coverage figure sitting next to it saying otherwise.
"""

from __future__ import annotations

import sqlite3
import statistics
from datetime import datetime, timedelta

from frostline.chambers import EXCURSION_SEVERITIES
from frostline.monitoring import (
    DEFAULT_ACTIVATION_ENERGY_KJ_PER_MOL,
    Record,
    chamber_filter,
    mean_kinetic_temperature_milli,
    readings_by_sensor,
    resolve_window,
    window_dict,
)
from frostline.timeutil import format_ts, minutes_between, parse_ts
from frostline.validation import format_temp, require_positive_int


def _band_seconds(
    series: list[tuple[datetime, int]],
    *,
    band_min: int,
    band_max: int,
    end: datetime,
    max_gap_minutes: int,
) -> tuple[int, int]:
    """(in-band, known) seconds for one sensor under LVCF with a gap cap."""
    in_band = 0
    known = 0
    cap = timedelta(minutes=max_gap_minutes)
    for index, (moment, temp) in enumerate(series):
        hold_until = series[index + 1][0] if index + 1 < len(series) else end
        hold_until = min(hold_until, moment + cap, end)
        seconds = max(0, int((hold_until - moment).total_seconds()))
        known += seconds
        if band_min <= temp <= band_max:
            in_band += seconds
    return in_band, known


def _excursion_overlap(
    conn: sqlite3.Connection,
    chamber: sqlite3.Row,
    start: datetime,
    end: datetime,
) -> Record:
    rows = conn.execute(
        "SELECT * FROM excursions WHERE chamber_id = ? AND started_at <= ? "
        "AND (ended_at = '' OR ended_at >= ?) ORDER BY started_at, id",
        (int(chamber["id"]), format_ts(end), format_ts(start)),
    ).fetchall()
    by_severity = dict.fromkeys(EXCURSION_SEVERITIES, 0)
    minutes = 0
    worst: int | None = None
    band_min, band_max = int(chamber["temp_min_milli"]), int(chamber["temp_max_milli"])
    for row in rows:
        by_severity[str(row["severity"])] += 1
        began = max(parse_ts(str(row["started_at"])), start)
        finished = min(parse_ts(str(row["ended_at"])) if row["ended_at"] else end, end)
        minutes += max(0, minutes_between(began, finished))
        peak = int(row["peak_milli"])
        deviation = peak - band_max if row["direction"] == "above" else band_min - peak
        worst = deviation if worst is None else max(worst, deviation)
    return {
        "excursion_count": len(rows),
        "unresolved_excursion_count": sum(1 for row in rows if row["status"] != "resolved"),
        "excursions_by_severity": by_severity,
        "excursion_minutes_in_window": minutes,
        "worst_deviation_milli": worst,
        "worst_deviation": format_temp(worst) if worst is not None else None,
        # The proof names every incident in the window, including
        # one raised by a reading that arrived late, with whether a
        # named operator has closed it with a note yet.
        "excursions": [
            {
                "id": int(row["id"]),
                "sensor_id": int(row["sensor_id"]),
                "started_at": str(row["started_at"]),
                "ended_at": str(row["ended_at"]) or None,
                "direction": str(row["direction"]),
                "severity": str(row["severity"]),
                "status": str(row["status"]),
                "peak_milli": int(row["peak_milli"]),
                "resolution_note": str(row["resolution_note"]),
            }
            for row in rows
        ],
    }


def _chamber_row(
    conn: sqlite3.Connection,
    entry: sqlite3.Row,
    *,
    grouped: dict[int, list[tuple[datetime, int]]],
    start: datetime,
    end: datetime,
    window_seconds: int,
    max_gap_minutes: int,
    activation_energy_kj_per_mol: float,
) -> Record:
    sensors = list(
        conn.execute(
            "SELECT * FROM sensors WHERE chamber_id = ? AND status != 'retired' ORDER BY code",
            (int(entry["id"]),),
        )
    )
    band_min, band_max = int(entry["temp_min_milli"]), int(entry["temp_max_milli"])
    in_band = known = 0
    temps: list[int] = []
    for sensor in sensors:
        series = grouped.get(int(sensor["id"]), [])
        temps.extend(temp for _, temp in series)
        sensor_in, sensor_known = _band_seconds(
            series,
            band_min=band_min,
            band_max=band_max,
            end=end,
            max_gap_minutes=max_gap_minutes,
        )
        in_band += sensor_in
        known += sensor_known
    possible = window_seconds * len(sensors)
    mkt = (
        mean_kinetic_temperature_milli(
            temps, activation_energy_kj_per_mol=activation_energy_kj_per_mol
        )
        if temps
        else None
    )
    return {
        "chamber_code": str(entry["code"]),
        "kind": str(entry["kind"]),
        "status": str(entry["status"]),
        "band_min": format_temp(band_min),
        "band_max": format_temp(band_max),
        "sensor_count": len(sensors),
        "reading_count": len(temps),
        "in_band_percent": round(100.0 * in_band / known, 2) if known else None,
        "coverage_percent": round(100.0 * known / possible, 2) if possible else None,
        "known_minutes": known // 60,
        "unknown_minutes": (possible - known) // 60 if possible else 0,
        "mean_milli": round(statistics.fmean(temps)) if temps else None,
        "min_milli": min(temps) if temps else None,
        "max_milli": max(temps) if temps else None,
        "mkt_milli": mkt,
        "mkt_temp": format_temp(mkt) if mkt is not None else None,
        **_excursion_overlap(conn, entry, start, end),
    }


def chamber_compliance(
    conn: sqlite3.Connection,
    *,
    chamber_code: str | None = None,
    since: str | None = None,
    until: str | None = None,
    at: str | None = None,
    max_gap_minutes: int,
    activation_energy_kj_per_mol: float = DEFAULT_ACTIVATION_ENERGY_KJ_PER_MOL,
) -> Record:
    """Per-chamber time-in-band, coverage, excursions, and MKT.

    ``max_gap_minutes`` is required, with no default: the operator
    states how long a reading may be carried forward under the
    site's compliance policy, and the report echoes the value used.
    Default window is 7 days. Decommissioned chambers are skipped
    unless named explicitly. ``in_band_percent`` is ``None`` when no
    sensor produced usable coverage, rather than a fabricated 100.
    """
    require_positive_int(max_gap_minutes, field="max gap minutes")
    chamber = chamber_filter(conn, chamber_code)
    start, end = resolve_window(since=since, until=until, at=at, default_hours=24 * 7)
    if chamber is not None:
        chambers = [chamber]
    else:
        chambers = list(
            conn.execute("SELECT * FROM chambers WHERE status != 'decommissioned' ORDER BY code")
        )
    grouped = readings_by_sensor(conn, start, end)
    window_seconds = int((end - start).total_seconds())
    return {
        "window": window_dict(start, end),
        "max_gap_minutes": max_gap_minutes,
        "activation_energy_kj_per_mol": activation_energy_kj_per_mol,
        "chambers": [
            _chamber_row(
                conn,
                entry,
                grouped=grouped,
                start=start,
                end=end,
                window_seconds=window_seconds,
                max_gap_minutes=max_gap_minutes,
                activation_energy_kj_per_mol=activation_energy_kj_per_mol,
            )
            for entry in chambers
        ],
    }


__all__ = ["chamber_compliance"]
