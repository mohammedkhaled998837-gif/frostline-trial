"""Chamber defrost schedules.

One weekly run per schedule: weekday (Monday first), UTC start,
duration. Enabled runs on one chamber must not overlap anywhere
in the weekly cycle, Sunday spill into Monday included; touching
runs share cleanly and disabled runs never block. ``next_run`` is
the first run starting at or after a moment; ``check_defrost``
reports a run covering a moment, spillover included. Cleaning
and stored-row judgement live in :mod:`frostline.defrost_common`.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline import audit
from frostline.chambers_common import CHAMBER_STATUSES
from frostline.db import fetch_all, transaction
from frostline.defrost_common import (
    _MAX_ID,
    MAX_DURATION_MINUTES,
    MAX_NOTE,
    WEEKDAYS,
    _clean_duration,
    _clean_id,
    _clean_moment,
    _clean_note,
    _judge_chamber_set,
    _overlaps,
    _present,
)
from frostline.defrost_schema import require_defrost_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.holidaypack_common import clean_actor
from frostline.holidays_common import _clean_bool
from frostline.schema_common import tables_present
from frostline.sitehours_common import parse_time, parse_weekday
from frostline.timeutil import creation_stamps, format_ts, now_ts
from frostline.validation import require_code, require_pagination

_SELECT = "SELECT * FROM chamber_defrost_schedules"
_audit = audit.entity_recorder("chamber_defrost_schedule", "defrost")

__all__ = [
    "MAX_DURATION_MINUTES",
    "MAX_NOTE",
    "WEEKDAYS",
    "check_defrost",
    "create_schedule",
    "delete_schedule",
    "get_schedule",
    "list_schedules",
    "next_run",
    "upcoming",
    "update_schedule",
]


def _row(conn: sqlite3.Connection, schedule_id: int) -> sqlite3.Row:
    rows = fetch_all(conn, f"{_SELECT} WHERE id = ?", (schedule_id,))
    if not rows:
        raise NotFoundError("chamber defrost schedule", schedule_id)
    return rows[0]


def _chamber_schedules(conn: sqlite3.Connection, chamber_code: str) -> list[dict[str, Any]]:
    """Every schedule on one chamber, presented and judged as a set."""
    sql = f"{_SELECT} WHERE chamber_code = ? COLLATE NOCASE ORDER BY weekday, starts_at, id"
    rows = fetch_all(conn, sql, (chamber_code,))
    schedules = [_present(row) for row in rows]
    _judge_chamber_set(schedules)
    return schedules


def _require_chamber(conn: sqlite3.Connection, chamber_code: str, *, for_write: bool) -> None:
    """Real chamber required; decommissioned takes no new/re-enabled runs."""
    if not tables_present(conn, ("chambers",)):
        return
    rows = fetch_all(
        conn, "SELECT code, status FROM chambers WHERE code = ? COLLATE NOCASE", (chamber_code,)
    )
    if not rows:
        raise NotFoundError("chamber", chamber_code)
    if len(rows) > 1:
        raise DatabaseError(f"chamber {chamber_code} is incoherent: duplicate identity rows")
    if rows[0]["status"] not in CHAMBER_STATUSES:
        raise DatabaseError(
            f"chamber {chamber_code} is incoherent: unknown status {rows[0]['status']!r}"
        )
    if for_write and rows[0]["status"] == "decommissioned":
        raise StateError(f"chamber {chamber_code} is decommissioned and takes no defrost schedules")


def _refuse_clash(
    conn: sqlite3.Connection, candidate: dict[str, Any], *, exclude_id: int = 0
) -> None:
    """Refuse an identity twin or an enabled overlap on the chamber."""
    for other in _chamber_schedules(conn, candidate["chamber_code"]):
        if other["id"] == exclude_id:
            continue
        if (other["weekday"], other["starts_at"]) == (candidate["weekday"], candidate["starts_at"]):
            raise ConflictError(
                f"chamber {candidate['chamber_code']} already has a defrost schedule on "
                f"{other['day']} at {other['starts_at']} (id {other['id']})"
            )
        if candidate["enabled"] and other["enabled"] and _overlaps(candidate, other):
            raise ConflictError(
                f"defrost run on {candidate['day']} at {candidate['starts_at']} for "
                f"{candidate['duration_minutes']} minutes overlaps schedule {other['id']} "
                f"on {other['day']} at {other['starts_at']} for "
                f"{other['duration_minutes']} minutes on chamber {candidate['chamber_code']}"
            )


def create_schedule(
    conn: sqlite3.Connection,
    chamber_code: str,
    weekday: str | int,
    starts_at: str,
    duration_minutes: int,
    *,
    note: str | None = None,
    enabled: bool = True,
    actor: str | None = None,
) -> dict[str, Any]:
    """Record one weekly defrost run for a chamber (see module docstring)."""
    require_defrost_schema(conn)
    candidate: dict[str, Any] = {
        "chamber_code": require_code(chamber_code, field="chamber code"),
        "weekday": parse_weekday(weekday),
        "starts_at": parse_time(starts_at, field="defrost start"),
        "duration_minutes": _clean_duration(duration_minutes),
        "note": _clean_note(note),
        "enabled": _clean_bool(enabled, field="enabled"),
    }
    candidate["day"] = WEEKDAYS[candidate["weekday"]]
    cleaned_actor = clean_actor(actor)
    created = now_ts()
    with transaction(conn):
        _require_chamber(conn, candidate["chamber_code"], for_write=True)
        _refuse_clash(conn, candidate)
        cursor = conn.execute(
            "INSERT INTO chamber_defrost_schedules (chamber_code, weekday, starts_at, "
            "duration_minutes, note, enabled, created_at, created_by, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                candidate["chamber_code"],
                candidate["weekday"],
                candidate["starts_at"],
                candidate["duration_minutes"],
                candidate["note"],
                int(candidate["enabled"]),
                *creation_stamps(created, cleaned_actor),
            ),
        )
        schedule_id = int(cursor.lastrowid or 0)
        entity_id = f"{candidate['chamber_code']}/{schedule_id}"
        _audit(conn, cleaned_actor, "created", entity_id, dict(candidate))
        return _present(_row(conn, schedule_id))


def get_schedule(conn: sqlite3.Connection, schedule_id: int) -> dict[str, Any]:
    """One defrost schedule by id, enabled or not."""
    require_defrost_schema(conn)
    shown = _present(_row(conn, _clean_id(schedule_id)))
    _require_chamber(conn, shown["chamber_code"], for_write=False)
    _chamber_schedules(conn, shown["chamber_code"])
    return shown


def list_schedules(
    conn: sqlite3.Connection,
    *,
    chamber_code: str | None = None,
    weekday: str | int | None = None,
    enabled: bool | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Schedules in chamber/week order, optionally filtered."""
    require_defrost_schema(conn)
    require_pagination(limit, offset)
    cleaned_chamber = (
        require_code(chamber_code, field="chamber code") if chamber_code is not None else None
    )
    cleaned_weekday = parse_weekday(weekday) if weekday is not None else None
    cleaned_enabled = _clean_bool(enabled, field="enabled") if enabled is not None else None
    rows = fetch_all(conn, f"{_SELECT} ORDER BY chamber_code, weekday, starts_at, id", ())
    shown = [_present(row) for row in rows]
    by_chamber: dict[str, list[dict[str, Any]]] = {}
    for schedule in shown:
        by_chamber.setdefault(schedule["chamber_code"], []).append(schedule)
    for code, schedules in by_chamber.items():
        _require_chamber(conn, code, for_write=False)
        _judge_chamber_set(schedules)
    kept = [
        schedule
        for schedule in shown
        if (cleaned_chamber is None or schedule["chamber_code"] == cleaned_chamber)
        and (cleaned_weekday is None or schedule["weekday"] == cleaned_weekday)
        and (cleaned_enabled is None or schedule["enabled"] == cleaned_enabled)
    ]
    return kept[offset : offset + limit]


def update_schedule(
    conn: sqlite3.Connection,
    schedule_id: int,
    *,
    weekday: str | int | None = None,
    starts_at: str | None = None,
    duration_minutes: int | None = None,
    note: str | None = None,
    enabled: bool | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Move/resize/reword/enable/disable; ``None`` keeps, no-op audits nothing."""
    require_defrost_schema(conn)
    cleaned_id = _clean_id(schedule_id)
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        before = _present(_row(conn, cleaned_id))
        _chamber_schedules(conn, before["chamber_code"])
        after = {**before}
        if weekday is not None:
            after["weekday"] = parse_weekday(weekday)
        if starts_at is not None:
            after["starts_at"] = parse_time(starts_at, field="defrost start")
        if duration_minutes is not None:
            after["duration_minutes"] = _clean_duration(duration_minutes)
        if note is not None:
            after["note"] = _clean_note(note)
        if enabled is not None:
            after["enabled"] = _clean_bool(enabled, field="enabled")
        after["day"] = WEEKDAYS[after["weekday"]]
        fields = ("weekday", "starts_at", "duration_minutes", "note", "enabled")
        changed = [field for field in fields if before[field] != after[field]]
        if not changed:
            return {**before, "changed": []}
        timing = {"weekday", "starts_at", "duration_minutes"} & set(changed)
        # A timing change is a new pattern even while parked, and
        # enabling is a new run; only rewording/disabling is history.
        will_run = bool(timing or (after["enabled"] and "enabled" in changed))
        _require_chamber(conn, before["chamber_code"], for_write=will_run)
        _refuse_clash(conn, after, exclude_id=cleaned_id)
        conn.execute(
            "UPDATE chamber_defrost_schedules SET weekday = ?, starts_at = ?, "
            "duration_minutes = ?, note = ?, enabled = ?, updated_at = ?, updated_by = ? "
            "WHERE id = ?",
            (
                after["weekday"],
                after["starts_at"],
                after["duration_minutes"],
                after["note"],
                int(after["enabled"]),
                now_ts(),
                cleaned_actor,
                cleaned_id,
            ),
        )
        detail = {"chamber_code": before["chamber_code"], "changed": changed}
        _audit(conn, cleaned_actor, "updated", f"{before['chamber_code']}/{cleaned_id}", detail)
        shown = _present(_row(conn, cleaned_id))
    return {**shown, "changed": changed}


def delete_schedule(
    conn: sqlite3.Connection, schedule_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Delete a schedule outright; disabling parks it instead."""
    require_defrost_schema(conn)
    cleaned_id = _clean_id(schedule_id)
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        before = _present(_row(conn, cleaned_id))
        _chamber_schedules(conn, before["chamber_code"])
        conn.execute("DELETE FROM chamber_defrost_schedules WHERE id = ?", (cleaned_id,))
        _audit(
            conn, cleaned_actor, "deleted", f"{before['chamber_code']}/{cleaned_id}", dict(before)
        )
    return {**before, "deleted": True}


def _occurrence(schedule: dict[str, Any], moment: datetime, *, at_or_after: bool) -> datetime:
    """The run start at/after (or the latest at/before) a moment."""
    hour, minute = schedule["starts_at"].split(":")
    try:
        day = moment.date() + timedelta(days=(schedule["weekday"] - moment.weekday()) % 7)
        start = datetime(day.year, day.month, day.day, int(hour), int(minute), tzinfo=moment.tzinfo)
        if at_or_after and start < moment:
            start += timedelta(days=7)
        if not at_or_after and start > moment:
            start -= timedelta(days=7)
    except OverflowError:
        raise ValidationError(
            f"defrost run for chamber {schedule['chamber_code']} falls outside "
            "the representable calendar"
        ) from None
    return start


def _run(schedule: dict[str, Any], start: datetime) -> dict[str, Any]:
    try:
        end = start + timedelta(minutes=schedule["duration_minutes"])
    except OverflowError:
        raise ValidationError(
            f"defrost run for chamber {schedule['chamber_code']} falls outside "
            "the representable calendar"
        ) from None
    return {**schedule, "run_starts_at": format_ts(start), "run_ends_at": format_ts(end)}


def _runs(schedules: list[dict[str, Any]], moment: datetime) -> list[dict[str, Any]]:
    return [_run(s, _occurrence(s, moment, at_or_after=True)) for s in schedules if s["enabled"]]


def _next_for(schedules: list[dict[str, Any]], moment: datetime) -> dict[str, Any] | None:
    return min(_runs(schedules, moment), key=lambda run: run["run_starts_at"], default=None)


def next_run(
    conn: sqlite3.Connection, chamber_code: str, after: str | None = None
) -> dict[str, Any]:
    """The chamber's first enabled run starting at or after a moment."""
    require_defrost_schema(conn)
    cleaned_chamber = require_code(chamber_code, field="chamber code")
    moment = _clean_moment(after, field="after")
    _require_chamber(conn, cleaned_chamber, for_write=False)
    schedules = _chamber_schedules(conn, cleaned_chamber)
    nxt = _next_for(schedules, moment)
    return {"chamber_code": cleaned_chamber, "after": format_ts(moment), "next_run": nxt}


def upcoming(
    conn: sqlite3.Connection,
    *,
    chamber_code: str | None = None,
    after: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Each enabled schedule's next run, soonest first."""
    require_defrost_schema(conn)
    require_pagination(limit, 0)
    moment = _clean_moment(after, field="after")
    if chamber_code is not None:
        cleaned_chamber = require_code(chamber_code, field="chamber code")
        _require_chamber(conn, cleaned_chamber, for_write=False)
        schedules = _chamber_schedules(conn, cleaned_chamber)
    else:
        schedules = list_schedules(conn, limit=_MAX_ID)
    runs = _runs(schedules, moment)
    runs.sort(key=lambda run: (run["run_starts_at"], run["chamber_code"], run["id"]))
    return runs[:limit]


def check_defrost(
    conn: sqlite3.Connection, chamber_code: str, at: str | None = None
) -> dict[str, Any]:
    """Is the chamber defrosting at an instant (default: now)?"""
    require_defrost_schema(conn)
    cleaned_chamber = require_code(chamber_code, field="chamber code")
    moment = _clean_moment(at, field="at")
    _require_chamber(conn, cleaned_chamber, for_write=False)
    schedules = _chamber_schedules(conn, cleaned_chamber)
    current = []
    for schedule in schedules:
        if not schedule["enabled"]:
            continue
        start = _occurrence(schedule, moment, at_or_after=False)
        if start <= moment < start + timedelta(minutes=schedule["duration_minutes"]):
            current.append(_run(schedule, start))
    nxt = _next_for(schedules, moment)
    return {
        "chamber_code": cleaned_chamber,
        "at": format_ts(moment),
        "defrosting": bool(current),
        "current": current,
        "next_run": nxt,
    }
