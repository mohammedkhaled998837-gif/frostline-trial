"""Dock reports: period window and door utilization.

Split from :mod:`frostline.dock_reports` at the door seam: the
shared period helpers and the door-utilization report live here,
while the carrier reports stay there. ``dock_reports`` re-exports
these names so existing callers see one dock module.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from frostline.dock_presentation import _APPOINTMENT_SELECT, _DOOR_SELECT, Record
from frostline.dock_schema import require_dock_schema
from frostline.errors import ValidationError
from frostline.timeutil import minutes_between, parse_date, parse_ts


def _period_bounds(since: str, until: str) -> tuple[str, str, int]:
    """Inclusive UTC dates to a half-open range plus period minutes."""
    start_day = parse_date(since, field="since")
    end_day = parse_date(until, field="until")
    if end_day < start_day:
        raise ValidationError(f"until {until} is before since {since}")
    end_bound = (
        "9999-12-32T00:00:00Z"
        if end_day == date.max
        else f"{(end_day + timedelta(days=1)).isoformat()}T00:00:00Z"
    )
    period_minutes = ((end_day - start_day).days + 1) * 24 * 60
    return f"{start_day.isoformat()}T00:00:00Z", end_bound, period_minutes


def _period_appointments(
    conn: sqlite3.Connection, since: str, until: str
) -> tuple[str, str, int, list[sqlite3.Row]]:
    require_dock_schema(conn)
    start, end, period_minutes = _period_bounds(since, until)
    rows = conn.execute(
        _APPOINTMENT_SELECT + " WHERE a.window_start >= ? AND a.window_start < ? "
        "ORDER BY a.window_start, a.number",
        (start, end),
    ).fetchall()
    return start, end, period_minutes, list(rows)


def door_utilization(conn: sqlite3.Connection, *, since: str, until: str) -> Record:
    """Booked and occupied minutes per door against period minutes.

    Booked minutes count windows that were not cancelled or no-show
    (the door was genuinely held); occupied minutes count actual
    arrival-to-departure spans of completed appointments. Both are
    reported so a door that looks busy on paper but sits empty in
    fact is visible.
    """
    _start, _end, period_minutes, rows = _period_appointments(conn, since, until)
    doors = conn.execute(_DOOR_SELECT + " ORDER BY d.code").fetchall()
    by_door: dict[str, Record] = {
        str(door["code"]): {
            "door_code": door["code"],
            "kind": door["kind"],
            "status": door["status"],
            "appointments": 0,
            "booked_minutes": 0,
            "occupied_minutes": 0,
            "no_shows": 0,
            "cancelled": 0,
        }
        for door in doors
    }
    for row in rows:
        entry = by_door[str(row["door_code"])]
        if _count_appointment(entry, row):
            continue
        entry["booked_minutes"] += minutes_between(
            parse_ts(row["window_start"]), parse_ts(row["window_end"])
        )
        if row["arrived_at"] and row["departed_at"]:
            entry["occupied_minutes"] += max(
                0, minutes_between(parse_ts(row["arrived_at"]), parse_ts(row["departed_at"]))
            )
    result_rows = []
    for entry in by_door.values():
        booked = int(entry["booked_minutes"])
        entry["period_minutes"] = period_minutes
        entry["booked_basis_points"] = booked * 10_000 // period_minutes if period_minutes else 0
        result_rows.append(entry)
    return {"since": since, "until": until, "period_minutes": period_minutes, "doors": result_rows}


def _count_appointment(entry: Record, row: sqlite3.Row) -> bool:
    """Count one appointment; True when cancelled/no-show ends its tally."""
    entry["appointments"] += 1
    if row["status"] == "cancelled":
        entry["cancelled"] += 1
        return True
    if row["status"] == "no_show":
        entry["no_shows"] += 1
        return True
    return False
