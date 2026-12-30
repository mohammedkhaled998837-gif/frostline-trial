"""Excursion lifecycle and reporting.

Split from :mod:`frostline.chambers_monitoring`; the public names are
re-exported there so existing callers keep working. Returning to range
never resolves an excursion by itself: an operator must acknowledge
it and then resolve it with a note, so every cold-chain incident has
a named human and an explanation attached.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import (
    EXCURSION_SEVERITIES,
    EXCURSION_STATUSES,
    Record,
    chamber_row,
    excursion_dict,
    excursion_row,
    page,
    sensor_row,
)
from frostline.errors import StateError, ValidationError
from frostline.timeutil import normalize_ts, now_ts
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_text,
    where_clause,
)

_audit = audit.entity_recorder("excursion", "excursion")

_EXCURSION_SELECT = (
    "SELECT e.*, c.code AS chamber_code, s.code AS sensor_code, "
    "c.temp_min_milli AS band_min_milli, c.temp_max_milli AS band_max_milli "
    "FROM excursions e JOIN chambers c ON c.id = e.chamber_id "
    "JOIN sensors s ON s.id = e.sensor_id"
)


def get_excursion(conn: sqlite3.Connection, excursion_id: int) -> Record:
    return excursion_dict(excursion_row(conn, excursion_id))


def list_excursions(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    chamber_code: str | None = None,
    sensor_code: str | None = None,
    severity: str | None = None,
    ongoing_only: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> list[Record]:
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("e.status = ?")
        params.append(require_choice(status, EXCURSION_STATUSES, field="excursion status"))
    if severity is not None:
        clauses.append("e.severity = ?")
        params.append(require_choice(severity, EXCURSION_SEVERITIES, field="excursion severity"))
    if chamber_code is not None:
        chamber = chamber_row(conn, chamber_code)
        clauses.append("e.chamber_id = ?")
        params.append(int(chamber["id"]))
    if sensor_code is not None:
        sensor = sensor_row(conn, sensor_code)
        clauses.append("e.sensor_id = ?")
        params.append(int(sensor["id"]))
    if ongoing_only:
        clauses.append("e.ended_at = '' AND e.status != 'resolved'")
    where = where_clause(clauses)
    page_limit, page_offset = page(limit, offset)
    rows = conn.execute(
        f"{_EXCURSION_SELECT} {where} ORDER BY e.started_at DESC, e.id DESC LIMIT ? OFFSET ?",
        [*params, page_limit, page_offset],
    ).fetchall()
    return [excursion_dict(row) for row in rows]


def acknowledge_excursion(
    conn: sqlite3.Connection,
    excursion_id: int,
    *,
    actor: str | None = None,
    note: str = "",
) -> Record:
    """Acknowledge an open excursion: a named human has seen it."""
    excursion = excursion_row(conn, excursion_id)
    if excursion["status"] == "acknowledged":
        raise StateError(
            f"excursion {excursion_id} was already acknowledged by {excursion['acknowledged_by']}"
        )
    if excursion["status"] == "resolved":
        raise StateError(f"excursion {excursion_id} is already resolved")
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        conn.execute(
            "UPDATE excursions SET status = 'acknowledged', acknowledged_by = ?, "
            "acknowledged_at = ? WHERE id = ?",
            (actor_name(actor), now_ts(), excursion_id),
        )
        _audit(conn, actor, "acknowledge", excursion_id, {"note": clean_note})
    return get_excursion(conn, excursion_id)


def resolve_excursion(
    conn: sqlite3.Connection,
    excursion_id: int,
    *,
    actor: str | None = None,
    note: str,
) -> Record:
    """Resolve an acknowledged excursion whose temperature recovered.

    Resolution requires acknowledgement first, an end time (the
    chamber is back in range), and a note explaining what happened.
    """
    excursion = excursion_row(conn, excursion_id)
    clean_note = require_text(note, field="resolution note", max_length=1000)
    if excursion["status"] == "resolved":
        raise StateError(f"excursion {excursion_id} is already resolved")
    if excursion["status"] == "open":
        raise StateError(f"excursion {excursion_id} must be acknowledged before it can be resolved")
    if excursion["ended_at"] == "":
        raise StateError(
            f"excursion {excursion_id} is still ongoing in chamber "
            f"{excursion['chamber_code']}; it cannot be resolved until the "
            "temperature returns to range"
        )
    with db_module.transaction(conn):
        conn.execute(
            "UPDATE excursions SET status = 'resolved', resolved_by = ?, "
            "resolution_note = ? WHERE id = ?",
            (actor_name(actor), clean_note, excursion_id),
        )
        _audit(conn, actor, "resolve", excursion_id, {"note": clean_note})
    return get_excursion(conn, excursion_id)


def excursion_report(
    conn: sqlite3.Connection,
    *,
    chamber_code: str | None = None,
    since: str | None = None,
    until: str | None = None,
    status: str | None = None,
) -> Record:
    """Aggregate excursion counts, durations, and affected chambers."""
    clauses: list[str] = []
    params: list[object] = []
    if chamber_code is not None:
        chamber = chamber_row(conn, chamber_code)
        clauses.append("e.chamber_id = ?")
        params.append(int(chamber["id"]))
    if status is not None:
        clauses.append("e.status = ?")
        params.append(require_choice(status, EXCURSION_STATUSES, field="excursion status"))
    since_text = normalize_ts(since, field="since") if since else ""
    until_text = normalize_ts(until, field="until") if until else ""
    if since_text and until_text and until_text < since_text:
        raise ValidationError(f"until {until_text} is before since {since_text}")
    if since_text:
        clauses.append("e.started_at >= ?")
        params.append(since_text)
    if until_text:
        clauses.append("e.started_at <= ?")
        params.append(until_text)
    where = where_clause(clauses)
    rows = conn.execute(
        f"{_EXCURSION_SELECT} {where} ORDER BY e.started_at, e.id",
        params,
    ).fetchall()
    excursions = [excursion_dict(row) for row in rows]
    by_severity = dict.fromkeys(EXCURSION_SEVERITIES, 0)
    by_status = dict.fromkeys(EXCURSION_STATUSES, 0)
    by_direction = {"above": 0, "below": 0}
    for excursion in excursions:
        by_severity[str(excursion["severity"])] += 1
        by_status[str(excursion["status"])] += 1
        by_direction[str(excursion["direction"])] += 1
    finished = [e for e in excursions if not e["ongoing"]]
    durations = [int(e["duration_minutes"]) for e in finished]
    return {
        "chamber_code": chamber_code.upper() if chamber_code else None,
        "since": since_text,
        "until": until_text,
        "total": len(excursions),
        "ongoing": sum(1 for e in excursions if e["ongoing"]),
        "by_severity": by_severity,
        "by_status": by_status,
        "by_direction": by_direction,
        "affected_chambers": sorted({str(e["chamber_code"]) for e in excursions}),
        "total_duration_minutes": sum(durations),
        "longest_duration_minutes": max(durations) if durations else None,
        "average_duration_minutes": round(sum(durations) / len(durations)) if durations else None,
        "worst_peak_deviation_milli": max(
            (int(e["peak_deviation_milli"]) for e in excursions), default=None
        ),
    }
