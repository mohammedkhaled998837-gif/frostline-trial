"""Mapping analysis and calibration programme reports.

The analysis answers the three questions a mapping study exists
for: did every placement gather enough evidence, did every
placement mean stay inside the chamber band, and how evenly does
the room hold temperature (the spread between the hottest and
coldest placement means, plus each placement's deviation from the
room mean). All statistics are exact integer milli-degrees; means
round half-up once, at presentation.

Calibration programme reports live in
:mod:`frostline.mapping_calibration_reports` and are re-exported
from here, so callers may import them from either module.
"""

from __future__ import annotations

import sqlite3

from frostline.chambers_common import Record
from frostline.mapping import study_row
from frostline.mapping_schema import require_mapping_schema
from frostline.validation import format_temp, require_code


def _mean_milli(total: int, count: int) -> int:
    """Exact mean of milli-degrees, rounded half-up once."""
    return (2 * total + count) // (2 * count)


def _bp(part: int, whole: int) -> int | None:
    """Basis points, floored; ``None`` when undefined."""
    if whole <= 0:
        return None
    return part * 10_000 // whole


def analyse_study(conn: sqlite3.Connection, number: str) -> Record:
    """Uniformity analysis for one study, whatever its status.

    ``verdict`` is the verdict the evidence supports right now;
    ``coverage_met`` separates "not enough evidence yet" from a
    genuine fail, so completion can refuse the former and stamp
    the latter.
    """
    require_mapping_schema(conn)
    study = study_row(conn, number)
    band_min = int(study["band_min_milli"])
    band_max = int(study["band_max_milli"])
    placements = conn.execute(
        "SELECT p.*, s.code AS sensor_code FROM mapping_placements p "
        "LEFT JOIN sensors s ON s.id = p.sensor_id "
        "WHERE p.study_id = ? ORDER BY p.label",
        (study["id"],),
    ).fetchall()
    stats: list[Record] = []
    total_sum = 0
    total_count = 0
    in_band = 0
    for placement in placements:
        row = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(temp_milli), 0) AS total, "
            "MIN(temp_milli) AS lo, MAX(temp_milli) AS hi, "
            "SUM(CASE WHEN temp_milli BETWEEN ? AND ? THEN 1 ELSE 0 END) AS in_band "
            "FROM mapping_readings WHERE placement_id = ?",
            (band_min, band_max, placement["id"]),
        ).fetchone()
        count = int(row["n"]) if row is not None else 0
        entry: Record = {
            "label": str(placement["label"]),
            "sensor_code": placement["sensor_code"],
            "logger_code": str(placement["logger_code"]),
            "zone": str(placement["zone"]),
            "level": str(placement["level"]),
            "reading_count": count,
            "mean_milli": None,
            "min_milli": None,
            "max_milli": None,
            "deviation_milli": None,
            "in_band_bp": None,
        }
        if count:
            total = int(row["total"])
            entry["mean_milli"] = _mean_milli(total, count)
            entry["min_milli"] = int(row["lo"])
            entry["max_milli"] = int(row["hi"])
            entry["in_band_bp"] = _bp(int(row["in_band"] or 0), count)
            total_sum += total
            total_count += count
            in_band += int(row["in_band"] or 0)
        stats.append(entry)
    reasons: list[str] = []
    min_readings = int(study["min_readings"])
    if not stats:
        reasons.append("study has no placements")
    reasons.extend(
        f"placement {entry['label']} has {entry['reading_count']} of "
        f"{min_readings} required readings"
        for entry in stats
        if int(entry["reading_count"]) < min_readings
    )
    coverage_met = not reasons
    room_mean = _mean_milli(total_sum, total_count) if total_count else None
    means = [int(entry["mean_milli"]) for entry in stats if entry["mean_milli"] is not None]
    spread = max(means) - min(means) if means else None
    hot = cold = None
    if means and room_mean is not None:
        for entry in stats:
            if entry["mean_milli"] is not None:
                entry["deviation_milli"] = int(entry["mean_milli"]) - room_mean
        measured = [entry for entry in stats if entry["mean_milli"] is not None]
        hot = max(measured, key=lambda e: int(e["mean_milli"]))["label"]
        cold = min(measured, key=lambda e: int(e["mean_milli"]))["label"]
        if spread is not None and spread > int(study["tolerance_milli"]):
            reasons.append(
                f"spread {format_temp(spread)} exceeds tolerance "
                f"{format_temp(int(study['tolerance_milli']))}"
            )
        for entry in stats:
            mean = entry["mean_milli"]
            if mean is not None and not band_min <= int(mean) <= band_max:
                reasons.append(
                    f"placement {entry['label']} mean {format_temp(int(mean))} "
                    f"is outside the chamber band"
                )
    verdict = "pass" if coverage_met and not reasons else "fail"
    return {
        "number": str(study["number"]),
        "chamber_code": str(study["chamber_code"]),
        "status": str(study["status"]),
        "window_start": str(study["window_start"]),
        "window_end": str(study["window_end"]),
        "tolerance_milli": int(study["tolerance_milli"]),
        "min_readings": min_readings,
        "placement_count": len(stats),
        "reading_count": total_count,
        "room_mean_milli": room_mean,
        "room_mean": format_temp(room_mean) if room_mean is not None else None,
        "spread_milli": spread,
        "spread": format_temp(spread) if spread is not None else None,
        "hot_spot": hot,
        "cold_spot": cold,
        "in_band_bp": _bp(in_band, total_count),
        "coverage_met": coverage_met,
        "verdict": verdict,
        "reasons": reasons,
        "placements": stats,
    }


def uniformity_report(conn: sqlite3.Connection, *, chamber_code: str | None = None) -> Record:
    """Latest completed study per chamber, with its spread and verdict."""
    require_mapping_schema(conn)
    clause = ""
    params: list[object] = []
    if chamber_code is not None:
        clause = "AND c.code = ?"
        params.append(require_code(chamber_code, field="chamber code"))
    rows = conn.execute(
        "SELECT s.number, s.verdict, s.completed_at, c.code AS chamber_code "  # noqa: S608
        "FROM mapping_studies s JOIN chambers c ON c.id = s.chamber_id "
        f"WHERE s.status = 'completed' {clause} "
        "ORDER BY c.code, s.completed_at DESC, s.id DESC",
        params,
    ).fetchall()
    latest: dict[str, Record] = {}
    for row in rows:
        code = str(row["chamber_code"])
        if code in latest:
            continue
        analysis = analyse_study(conn, str(row["number"]))
        latest[code] = {
            "chamber_code": code,
            "study_number": str(row["number"]),
            "verdict": str(row["verdict"]),
            "completed_at": str(row["completed_at"]),
            "spread_milli": analysis["spread_milli"],
            "hot_spot": analysis["hot_spot"],
            "cold_spot": analysis["cold_spot"],
            "in_band_bp": analysis["in_band_bp"],
        }
    chambers = [latest[code] for code in sorted(latest)]
    return {
        "chambers": chambers,
        "mapped_chambers": len(chambers),
        "passing": sum(1 for entry in chambers if entry["verdict"] == "pass"),
        "failing": sum(1 for entry in chambers if entry["verdict"] == "fail"),
    }


# Calibration programme reports, re-exported so callers keep one
# import; defined in mapping_calibration_reports.
from frostline.mapping_calibration_reports import calibration_overdue as calibration_overdue  # noqa: E402, PLC0414
from frostline.mapping_calibration_reports import drift_report as drift_report  # noqa: E402, PLC0414
