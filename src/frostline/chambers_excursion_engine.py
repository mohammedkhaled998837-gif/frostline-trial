"""The excursion engine driven by temperature readings.

Split out of :mod:`frostline.chambers_monitoring`, which keeps the
write path (recording readings) and re-exports these helpers. A
reading outside the chamber band opens an excursion, further
out-of-band readings in the same direction extend it, and the first
reading back inside the band -- or across the whole band -- stamps
its end time and finalizes its severity grade.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from frostline import audit
from frostline.chambers_common import UNGRADED, grade_excursion
from frostline.timeutil import minutes_between, parse_ts

_audit_excursion = audit.entity_recorder("excursion", "excursion")


@dataclass(frozen=True)
class _Reading:
    """One judged reading and the excursion context it carries."""

    chamber: sqlite3.Row
    sensor: sqlite3.Row
    direction: str
    deviation: int
    temp_milli: int
    recorded_at: str
    actor: str | None


def _deviation(temp_milli: int, band_min: int, band_max: int) -> tuple[str, int]:
    """Direction and size of a band breach; deviation 0 means in range."""
    if temp_milli > band_max:
        return "above", temp_milli - band_max
    if temp_milli < band_min:
        return "below", band_min - temp_milli
    return "", 0


def _ongoing_excursion(conn: sqlite3.Connection, sensor_id: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM excursions WHERE sensor_id = ? AND ended_at = '' "
        "AND status != 'resolved' ORDER BY id DESC LIMIT 1",
        (sensor_id,),
    ).fetchone()
    return row


def _open_excursion(conn: sqlite3.Connection, reading: _Reading) -> int:
    cursor = conn.execute(
        "INSERT INTO excursions (chamber_id, sensor_id, started_at, ended_at, "
        "peak_milli, direction, severity, status) VALUES (?, ?, ?, '', ?, ?, ?, 'open')",
        (
            reading.chamber["id"],
            reading.sensor["id"],
            reading.recorded_at,
            reading.temp_milli,
            reading.direction,
            grade_excursion(reading.chamber, reading.deviation, 0),
        ),
    )
    excursion_id = int(cursor.lastrowid or 0)
    _audit_excursion(
        conn,
        reading.actor,
        "open",
        excursion_id,
        {
            "chamber_code": str(reading.chamber["code"]),
            "sensor_code": str(reading.sensor["code"]),
            "direction": reading.direction,
            "temp_milli": reading.temp_milli,
        },
    )
    return excursion_id


def _excursion_grade(
    conn: sqlite3.Connection,
    excursion: sqlite3.Row,
    peak: int,
    *,
    band_min: int,
    band_max: int,
    at: str,
) -> tuple[str, int]:
    """Severity grade and duration for an excursion peak as of ``at``.

    Graded only by thresholds the operator stated for the chamber;
    an unconfigured chamber's excursion stays ungraded.
    """
    _, deviation = _deviation(peak, band_min, band_max)
    duration = max(0, minutes_between(parse_ts(str(excursion["started_at"])), parse_ts(at)))
    chamber = conn.execute(
        "SELECT * FROM chambers WHERE id = ?", (excursion["chamber_id"],)
    ).fetchone()
    if chamber is None:  # pragma: no cover - foreign key guarantees the row
        return UNGRADED, duration
    return grade_excursion(chamber, deviation, duration), duration


def _close_excursion(
    conn: sqlite3.Connection,
    excursion: sqlite3.Row,
    *,
    band_min: int,
    band_max: int,
    ended_at: str,
    actor: str | None,
) -> None:
    """Stamp the end of an excursion and finalize its severity grade."""
    grade, duration = _excursion_grade(
        conn,
        excursion,
        int(excursion["peak_milli"]),
        band_min=band_min,
        band_max=band_max,
        at=ended_at,
    )
    conn.execute(
        "UPDATE excursions SET ended_at = ?, severity = ? WHERE id = ?",
        (ended_at, grade, excursion["id"]),
    )
    _audit_excursion(
        conn,
        actor,
        "close",
        int(excursion["id"]),
        {"ended_at": ended_at, "duration_minutes": duration},
    )


def _extend_excursion(
    conn: sqlite3.Connection,
    excursion: sqlite3.Row,
    *,
    band_min: int,
    band_max: int,
    temp_milli: int,
    recorded_at: str,
    actor: str | None,
) -> None:
    peak = int(excursion["peak_milli"])
    peak = max(peak, temp_milli) if excursion["direction"] == "above" else min(peak, temp_milli)
    grade, _duration = _excursion_grade(
        conn, excursion, peak, band_min=band_min, band_max=band_max, at=recorded_at
    )
    conn.execute(
        "UPDATE excursions SET peak_milli = ?, severity = ? WHERE id = ?",
        (peak, grade, excursion["id"]),
    )
    _audit_excursion(
        conn, actor, "extend", int(excursion["id"]), {"peak_milli": peak, "temp_milli": temp_milli}
    )


def reconcile_out_of_band(conn: sqlite3.Connection, reading: _Reading) -> tuple[int, str]:
    """Raise (or extend) the excursion for an out-of-band reading.

    Live readings drive excursions in arrival order, but evidence
    also arrives late: a backdated reading typed in after later
    readings, or a logger file imported days afterwards. However
    late it arrives, a reading outside the band is an incident a
    named operator must acknowledge and resolve with a note, so it
    is reconciled against the contiguous out-of-band run it belongs
    to: an excursion already covering that run is extended (and
    reopened if worse evidence lands after it was resolved), and a
    run with no excursion gets one, ending where the temperature
    first came back inside the band if that reading is already
    known. Stored readings and excursions are never rewritten
    beyond that extension.
    """
    chamber = reading.chamber
    band_min, band_max = int(chamber["temp_min_milli"]), int(chamber["temp_max_milli"])
    rows = conn.execute(
        "SELECT recorded_at, temp_milli FROM readings WHERE sensor_id = ? ORDER BY recorded_at, id",
        (reading.sensor["id"],),
    ).fetchall()
    moments = [str(row["recorded_at"]) for row in rows]
    index = moments.index(reading.recorded_at)
    first = index
    while first > 0 and _deviation(int(rows[first - 1]["temp_milli"]), band_min, band_max)[0] == (
        reading.direction
    ):
        first -= 1
    last = index
    while (
        last + 1 < len(rows)
        and _deviation(int(rows[last + 1]["temp_milli"]), band_min, band_max)[0]
        == reading.direction
    ):
        last += 1
    run_start = moments[first]
    run_last = moments[last]
    ended_at = moments[last + 1] if last + 1 < len(rows) else ""
    temps = [int(row["temp_milli"]) for row in rows[first : last + 1]]
    peak = max(temps) if reading.direction == "above" else min(temps)
    existing = conn.execute(
        "SELECT * FROM excursions WHERE sensor_id = ? AND direction = ? "
        "AND started_at <= ? AND (ended_at = '' OR ended_at >= ?) "
        "ORDER BY started_at, id LIMIT 1",
        (reading.sensor["id"], reading.direction, run_last, run_start),
    ).fetchone()
    if (
        existing is not None
        and not str(existing["ended_at"])
        and first > 0
        and moments[first - 1] > str(existing["started_at"])
    ):
        # The temperature came back inside the band between the
        # ongoing excursion and this run (an imported in-range
        # reading does not close anything by itself), so that
        # excursion ended at the return to range and this run is a
        # separate incident.
        _close_excursion(
            conn,
            existing,
            band_min=band_min,
            band_max=band_max,
            ended_at=moments[first - 1],
            actor=reading.actor,
        )
        existing = None
    if existing is None:
        excursion_id = _open_excursion(
            conn,
            _Reading(
                chamber=chamber,
                sensor=reading.sensor,
                direction=reading.direction,
                deviation=reading.deviation,
                temp_milli=peak,
                recorded_at=run_start,
                actor=reading.actor,
            ),
        )
        if ended_at:
            opened = conn.execute(
                "SELECT * FROM excursions WHERE id = ?", (excursion_id,)
            ).fetchone()
            _close_excursion(
                conn,
                opened,
                band_min=band_min,
                band_max=band_max,
                ended_at=ended_at,
                actor=reading.actor,
            )
        return excursion_id, "opened"
    started_at = min(str(existing["started_at"]), run_start)
    existing_peak = int(existing["peak_milli"])
    merged_peak = (
        max(existing_peak, peak) if reading.direction == "above" else min(existing_peak, peak)
    )
    existing_ended = str(existing["ended_at"])
    if not existing_ended:
        merged_ended = ended_at if ended_at and ended_at > str(existing["started_at"]) else ""
        # An ongoing excursion that starts after this run's return to
        # range is a later incident, not this run's ending.
        if merged_ended and merged_ended <= str(existing["started_at"]):
            merged_ended = ""
    else:
        merged_ended = max(existing_ended, ended_at) if ended_at else existing_ended
    grade_at = merged_ended or run_last
    _, deviation = _deviation(merged_peak, band_min, band_max)
    duration = max(0, minutes_between(parse_ts(started_at), parse_ts(grade_at)))
    worsened = (
        merged_peak != existing_peak
        or started_at != str(existing["started_at"])
        or merged_ended != existing_ended
    )
    reopen = str(existing["status"]) == "resolved" and worsened
    conn.execute(
        "UPDATE excursions SET started_at = ?, ended_at = ?, peak_milli = ?, "
        "severity = ?, status = CASE WHEN ? THEN 'open' ELSE status END, "
        "acknowledged_by = CASE WHEN ? THEN '' ELSE acknowledged_by END, "
        "acknowledged_at = CASE WHEN ? THEN '' ELSE acknowledged_at END, "
        "resolved_by = CASE WHEN ? THEN '' ELSE resolved_by END, "
        "resolution_note = CASE WHEN ? THEN '' ELSE resolution_note END "
        "WHERE id = ?",
        (
            started_at,
            merged_ended,
            merged_peak,
            grade_excursion(chamber, deviation, duration),
            reopen,
            reopen,
            reopen,
            reopen,
            reopen,
            existing["id"],
        ),
    )
    _audit_excursion(
        conn,
        reading.actor,
        "reopen" if reopen else "extend",
        int(existing["id"]),
        {"peak_milli": merged_peak, "temp_milli": reading.temp_milli, "late": True},
    )
    return int(existing["id"]), "reopened" if reopen else "extended"


def reconcile_return_to_range(
    conn: sqlite3.Connection,
    *,
    chamber: sqlite3.Row,
    sensor: sqlite3.Row,
    recorded_at: str,
    actor: str | None,
) -> int | None:
    """Close an ongoing excursion at a late/imported in-range reading.

    Only a genuine return to range counts: the reading before this
    one must be out of band in the excursion's direction. If a
    further breach already follows in the stored readings, it is a
    separate incident and is reconciled in turn, so closing the
    first excursion never buries the second.
    """
    band_min, band_max = int(chamber["temp_min_milli"]), int(chamber["temp_max_milli"])
    ongoing = _ongoing_excursion(conn, int(sensor["id"]))
    if ongoing is None or str(ongoing["started_at"]) >= recorded_at:
        return None
    previous = conn.execute(
        "SELECT recorded_at, temp_milli FROM readings WHERE sensor_id = ? "
        "AND recorded_at < ? ORDER BY recorded_at DESC, id DESC LIMIT 1",
        (sensor["id"], recorded_at),
    ).fetchone()
    if previous is None:
        return None
    direction, _ = _deviation(int(previous["temp_milli"]), band_min, band_max)
    if direction != str(ongoing["direction"]):
        return None
    _close_excursion(
        conn,
        ongoing,
        band_min=band_min,
        band_max=band_max,
        ended_at=recorded_at,
        actor=actor,
    )
    later = conn.execute(
        "SELECT recorded_at, temp_milli FROM readings WHERE sensor_id = ? "
        "AND recorded_at > ? ORDER BY recorded_at, id",
        (sensor["id"], recorded_at),
    ).fetchall()
    for row in later:
        later_direction, later_deviation = _deviation(int(row["temp_milli"]), band_min, band_max)
        if later_direction:
            reconcile_out_of_band(
                conn,
                _Reading(
                    chamber=chamber,
                    sensor=sensor,
                    direction=later_direction,
                    deviation=later_deviation,
                    temp_milli=int(row["temp_milli"]),
                    recorded_at=str(row["recorded_at"]),
                    actor=actor,
                ),
            )
            break
    return int(ongoing["id"])


def _apply_to_excursions(conn: sqlite3.Connection, reading: _Reading) -> tuple[int | None, str]:
    chamber = reading.chamber
    band_min, band_max = int(chamber["temp_min_milli"]), int(chamber["temp_max_milli"])
    ongoing = _ongoing_excursion(conn, int(reading.sensor["id"]))

    def close_ongoing() -> None:
        if ongoing is not None:
            _close_excursion(
                conn,
                ongoing,
                band_min=band_min,
                band_max=band_max,
                ended_at=reading.recorded_at,
                actor=reading.actor,
            )

    if not reading.direction:
        if ongoing is None:
            return None, "none"
        close_ongoing()
        return int(ongoing["id"]), "closed"
    if ongoing is not None and ongoing["direction"] == reading.direction:
        _extend_excursion(
            conn,
            ongoing,
            band_min=band_min,
            band_max=band_max,
            temp_milli=reading.temp_milli,
            recorded_at=reading.recorded_at,
            actor=reading.actor,
        )
        return int(ongoing["id"]), "extended"
    # Temperature jumped across the whole band without an in-range
    # reading: the old excursion ends where the new one begins.
    close_ongoing()
    return _open_excursion(conn, reading), "opened"
