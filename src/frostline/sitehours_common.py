"""Cleaning and presentation for site time zones and opening hours.

Split out of :mod:`frostline.sitehours`: weekday/time parsing, the
hostile-text and lookalike guards for zones, notes, and actors, and
the fail-closed judgement of stored profile and window rows before
they are shown or used.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from frostline.errors import DatabaseError, ValidationError
from frostline.sites_common import require_timezone
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import (
    actor_name,
    optional_text,
    refuse_folding_lookalikes,
    refuse_hostile_text,
    require_code,
)

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MAX_NOTE = 500
_TIME_RE = re.compile(r"^([0-9]{1,2}):([0-9]{2})$")
# ZoneInfo resolves these keys, but they name the host machine's own
# zone rather than a place, so the same profile would mean different
# hours on a different machine.
_HOST_ZONES = frozenset({"localtime", "Factory", "posixrules"})


def parse_weekday(value: str | int) -> int:
    """Judge a weekday: 0-6 (Monday first), a name, or an abbreviation."""
    if isinstance(value, bool):
        raise ValidationError(f"weekday must be a day name or 0-6, got {value!r}")
    if isinstance(value, int):
        if 0 <= value <= 6:
            return value
        raise ValidationError(f"weekday must be between 0 and 6, got {value}")
    if isinstance(value, str):
        cleaned = value.strip().lower()
        names = {day: index for index, day in enumerate(WEEKDAYS)}
        names.update({day[:3]: index for index, day in enumerate(WEEKDAYS)})
        if cleaned in names:
            return names[cleaned]
        if re.fullmatch(r"[0-6]", cleaned):
            return int(cleaned)
    raise ValidationError(f"weekday must be a day name or 0-6, got {value!r}")


def parse_time(value: str, *, field: str, allow_midnight_end: bool = False) -> str:
    """Judge a wall-clock time (``HH:MM``); ``24:00`` only as a close."""
    match = _TIME_RE.fullmatch(value.strip()) if isinstance(value, str) else None
    if match is None:
        raise ValidationError(f"{field} must be a time like 08:00, got {value!r}")
    hour, minute = int(match.group(1)), int(match.group(2))
    if minute > 59 or hour > 24 or (hour == 24 and (minute != 0 or not allow_midnight_end)):
        raise ValidationError(f"{field} must be a time like 08:00, got {value!r}")
    return f"{hour:02d}:{minute:02d}"


def _minutes(clock: str) -> int:
    hour, minute = clock.split(":")
    return int(hour) * 60 + int(minute)


def _clean_window(opens_at: str, closes_at: str) -> tuple[str, str]:
    opens = parse_time(opens_at, field="opens at")
    closes = parse_time(closes_at, field="closes at", allow_midnight_end=True)
    if opens == closes:
        raise ValidationError(
            f"opening window {opens}-{closes} is empty; use 00:00-24:00 for a full day"
        )
    return opens, closes


def _clean_timezone(value: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"timezone must be an IANA name like UTC, got {value!r}")
    refuse_hostile_text(value, field="timezone", refuse_invisible=True)
    cleaned = require_timezone(value)
    if cleaned in _HOST_ZONES:
        raise ValidationError(
            f"timezone must be an IANA name like UTC or Europe/Berlin, got {value!r}"
        )
    return cleaned


def _clean_note(value: str | None) -> str:
    if value is not None and not isinstance(value, str):
        raise ValidationError(f"site hours note must be text, got {value!r}")
    cleaned = optional_text(value, field="site hours note", max_length=MAX_NOTE)
    refuse_hostile_text(cleaned, field="site hours note")
    return cleaned


def _clean_actor(actor: str | None) -> str:
    if actor is not None:
        if not isinstance(actor, str):
            raise ValidationError(f"actor must be text, got {actor!r}")
        refuse_hostile_text(actor, field="actor", refuse_invisible=True)
    cleaned = actor_name(actor)
    refuse_folding_lookalikes(cleaned, field="actor")
    return cleaned


def _judge_stamps(row: sqlite3.Row) -> str:
    """Canonicality problem with a row's stamps/actors, or ``""``."""
    for stamp in ("created_at", "updated_at"):
        if format_ts(parse_ts(str(row[stamp]), field=stamp)) != str(row[stamp]):
            return f"{stamp} is not canonical"
    if str(row["updated_at"]) < str(row["created_at"]):
        return "updated_at is before created_at"
    for who in ("created_by", "updated_by"):
        if _clean_actor(str(row[who])) != str(row[who]):
            return f"{who} is not canonical"
    return ""


def _present_profile(row: sqlite3.Row) -> dict[str, Any]:
    """One stored profile, judged fail-closed before it is shown or used."""
    try:
        site_code = require_code(str(row["site_code"]), field="site code")
        timezone = _clean_timezone(str(row["timezone"]))
        note = _clean_note(str(row["note"]))
        checks = [
            (site_code == str(row["site_code"]), "site code is not canonical"),
            (timezone == str(row["timezone"]), "timezone is not canonical"),
            (note == str(row["note"]), "note is not canonical"),
        ]
        problem = next((message for ok, message in checks if not ok), "")
        problem = problem or _judge_stamps(row)
    except ValidationError as exc:
        problem = str(exc)
    if problem:
        raise DatabaseError(f"site hours profile row {row['id']} is incoherent: {problem}")
    return {
        "id": int(row["id"]),
        "site_code": site_code,
        "timezone": timezone,
        "note": note,
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
        "updated_at": str(row["updated_at"]),
        "updated_by": str(row["updated_by"]),
    }


def _present_window(row: sqlite3.Row) -> dict[str, Any]:
    """One stored weekday window, judged fail-closed."""
    weekday = row["weekday"]
    try:
        site_code = require_code(str(row["site_code"]), field="site code")
        opens, closes = _clean_window(str(row["opens_at"]), str(row["closes_at"]))
        checks = [
            (isinstance(weekday, int) and 0 <= weekday <= 6, f"weekday {weekday!r} is not 0-6"),
            (site_code == str(row["site_code"]), "site code is not canonical"),
            (opens == str(row["opens_at"]), "opens_at is not canonical"),
            (closes == str(row["closes_at"]), "closes_at is not canonical"),
        ]
        problem = next((message for ok, message in checks if not ok), "")
        problem = problem or _judge_stamps(row)
    except ValidationError as exc:
        problem = str(exc)
    if problem:
        raise DatabaseError(f"site opening hours row {row['id']} is incoherent: {problem}")
    return {
        "weekday": weekday,
        "day": WEEKDAYS[int(weekday)],
        "closed": False,
        "opens_at": opens,
        "closes_at": closes,
        "overnight": _minutes(closes) < _minutes(opens),
    }
