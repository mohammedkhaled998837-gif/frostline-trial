"""Cleaning and presentation for chamber defrost schedules.

Split out of :mod:`frostline.defrost`: the field cleaners every
entry point must agree on and the fail-closed judgement of a
stored schedule row before it is shown or used. A row whose
stored code, weekday, start, duration, note, stamps, or actors
are not in the canonical form the service writes raises a typed
:class:`DatabaseError` instead of quietly presenting a schedule
its own identity lookup could never find.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from itertools import pairwise
from typing import Any

from frostline.errors import DatabaseError, ValidationError
from frostline.holidaypack_common import clean_actor
from frostline.sitehours_common import WEEKDAYS, parse_time
from frostline.timeutil import normalize_ts, parse_ts, utcnow
from frostline.validation import (
    optional_text,
    refuse_folding_lookalikes,
    refuse_hostile_text,
    require_code,
)

MAX_DURATION_MINUTES = 720
MAX_NOTE = 200
_WEEK_MINUTES = 7 * 24 * 60
_MAX_ID = 2**63 - 1

__all__ = [
    "MAX_DURATION_MINUTES",
    "MAX_NOTE",
    "WEEKDAYS",
]


def _clean_duration(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_DURATION_MINUTES:
        raise ValidationError(f"defrost duration must be 1-720 minutes, got {value!r}")
    return value


def _clean_note(value: str | None) -> str:
    if value is not None and not isinstance(value, str):
        raise ValidationError(f"defrost note must be text, got {value!r}")
    cleaned = optional_text(value, field="defrost note", max_length=MAX_NOTE)
    refuse_hostile_text(cleaned, field="defrost note", refuse_invisible=True)
    refuse_folding_lookalikes(cleaned, field="defrost note")
    return cleaned


def _clean_id(schedule_id: int) -> int:
    if type(schedule_id) is not int or not 1 <= schedule_id <= _MAX_ID:
        raise ValidationError(f"defrost schedule id must be positive, got {schedule_id!r}")
    return schedule_id


def _clean_moment(value: str | None, *, field: str) -> datetime:
    if value is None:
        return utcnow().replace(microsecond=0)
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be an ISO 8601 timestamp, got {value!r}")
    try:
        return parse_ts(value, field=field)
    except OverflowError:
        raise ValidationError(f"{field} is outside the calendar, got {value!r}") from None


def _start_minutes(schedule: dict[str, Any]) -> int:
    hour, minute = schedule["starts_at"].split(":")
    return int(schedule["weekday"]) * 1440 + int(hour) * 60 + int(minute)


def _incoherent(row: sqlite3.Row, reason: str) -> DatabaseError:
    return DatabaseError(f"chamber defrost schedule row {row['id']} is incoherent: {reason}")


def _judge_stamps(row: sqlite3.Row) -> None:
    for field in ("created_by", "updated_by"):
        if not row[field] or clean_actor(row[field]) != row[field]:
            raise _incoherent(row, f"{field} is not canonical")
    for field in ("created_at", "updated_at"):
        value = row[field]
        if not isinstance(value, str) or normalize_ts(value, field=field) != value:
            raise _incoherent(row, f"{field} is not canonical")
    if row["updated_at"] < row["created_at"]:
        raise _incoherent(row, "updated_at is before created_at")


def _present(row: sqlite3.Row) -> dict[str, Any]:
    """One stored schedule, judged fail-closed before it is shown."""
    try:
        weekday = row["weekday"]
        if type(weekday) is not int or not 0 <= weekday <= 6:
            raise _incoherent(row, f"weekday {weekday!r} is not 0-6")
        if type(row["enabled"]) is not int or row["enabled"] not in (0, 1):
            raise _incoherent(row, f"enabled {row['enabled']!r} is not 0 or 1")
        checks = (
            ("chamber_code", require_code(row["chamber_code"], field="chamber code")),
            ("starts_at", parse_time(row["starts_at"], field="defrost start")),
            ("duration_minutes", _clean_duration(row["duration_minutes"])),
            ("note", _clean_note(row["note"])),
        )
        for field, cleaned in checks:
            if cleaned != row[field]:
                raise _incoherent(row, f"{field} is not canonical")
        _judge_stamps(row)
    except (ValidationError, OverflowError) as exc:
        raise _incoherent(row, str(exc)) from None
    fields = (
        "chamber_code",
        "weekday",
        "starts_at",
        "duration_minutes",
        "note",
        "created_at",
        "created_by",
        "updated_at",
        "updated_by",
    )
    shown = {field: row[field] for field in fields}
    end = _start_minutes(shown) + shown["duration_minutes"]
    return {
        "id": int(row["id"]),
        **shown,
        "day": WEEKDAYS[shown["weekday"]],
        "enabled": bool(row["enabled"]),
        "ends_at": f"{(end % 1440) // 60:02d}:{end % 60:02d}",
        "crosses_midnight": end // 1440 != shown["weekday"],
    }


def _overlaps(first: dict[str, Any], second: dict[str, Any]) -> bool:
    """Weekly-cycle overlap, spill past Sunday included."""
    start, end = _start_minutes(first), _start_minutes(first) + first["duration_minutes"]
    other = _start_minutes(second)
    other_end = other + second["duration_minutes"]
    shifts = (-_WEEK_MINUTES, 0, _WEEK_MINUTES)
    return any(other + s < end and other_end + s > start for s in shifts)


def _judge_chamber_set(schedules: list[dict[str, Any]]) -> None:
    """Enabled runs on one chamber must not overlap each other."""
    enabled = [s for s in schedules if s["enabled"]]
    enabled.sort(key=lambda s: (_start_minutes(s), s["id"]))
    for earlier, later in pairwise(enabled):
        if _overlaps(earlier, later):
            raise DatabaseError(
                f"chamber defrost schedule row {later['id']} is incoherent: it overlaps "
                f"enabled schedule {earlier['id']} on chamber {later['chamber_code']}"
            )
    if len(enabled) > 1 and _overlaps(enabled[-1], enabled[0]):
        raise DatabaseError(
            f"chamber defrost schedule row {enabled[0]['id']} is incoherent: it overlaps "
            f"enabled schedule {enabled[-1]['id']} on chamber {enabled[0]['chamber_code']}"
        )
