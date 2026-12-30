"""Cleaning and stored-row judgement for calibration reminders.

Split from :mod:`frostline.calibremind`; the service module
re-exports the bounds so existing callers keep working. Stored
rows are re-judged fail-closed here: a hand-restored row that is
not exactly what the service would have written is incoherent,
never presented leniently.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.errors import DatabaseError, ValidationError
from frostline.holidaypack_common import clean_actor
from frostline.timeutil import normalize_ts, parse_ts, utcnow
from frostline.validation import (
    optional_text,
    refuse_folding_lookalikes,
    refuse_hostile_text,
    require_code,
)

MAX_INTERVAL_DAYS = 3650
MAX_WARN_DAYS = 365
MAX_NOTE = 200

__all__ = [
    "MAX_INTERVAL_DAYS",
    "MAX_NOTE",
    "MAX_WARN_DAYS",
]


def _clean_interval(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_INTERVAL_DAYS:
        raise ValidationError(
            f"calibration interval must be 1-{MAX_INTERVAL_DAYS} days, got {value!r}"
        )
    return value


def _clean_warn(value: int, interval_days: int) -> int:
    if type(value) is not int or not 0 <= value <= MAX_WARN_DAYS:
        raise ValidationError(f"warn-before must be 0-{MAX_WARN_DAYS} days, got {value!r}")
    if value > interval_days:
        raise ValidationError(
            f"warn-before ({value} days) cannot exceed the interval ({interval_days} days)"
        )
    return value


def _clean_note(value: str | None) -> str:
    if value is not None and not isinstance(value, str):
        raise ValidationError(f"reminder note must be text, got {value!r}")
    cleaned = optional_text(value, field="reminder note", max_length=MAX_NOTE)
    refuse_hostile_text(cleaned, field="reminder note", refuse_invisible=True)
    refuse_folding_lookalikes(cleaned, field="reminder note")
    return cleaned


def _clean_moment(value: str | None) -> datetime:
    if value is None:
        return utcnow().replace(microsecond=0)
    if not isinstance(value, str):
        raise ValidationError(f"at must be an ISO 8601 timestamp, got {value!r}")
    try:
        return parse_ts(value, field="at")
    except OverflowError:
        raise ValidationError(f"at is outside the calendar, got {value!r}") from None


def _incoherent(kind: str, row: sqlite3.Row, reason: str) -> DatabaseError:
    return DatabaseError(f"calibration reminder {kind} row {row['id']} is incoherent: {reason}")


def _judge_stamps(kind: str, row: sqlite3.Row) -> None:
    for field in ("created_by", "updated_by"):
        if not row[field] or clean_actor(row[field]) != row[field]:
            raise _incoherent(kind, row, f"{field} is not canonical")
    for field in ("created_at", "updated_at"):
        value = row[field]
        if not isinstance(value, str) or normalize_ts(value, field=field) != value:
            raise _incoherent(kind, row, f"{field} is not canonical")
    if row["updated_at"] < row["created_at"]:
        raise _incoherent(kind, row, "updated_at is before created_at")


def _present_rule(row: sqlite3.Row) -> dict[str, Any]:
    try:
        if type(row["enabled"]) is not int or row["enabled"] not in (0, 1):
            raise _incoherent("rule", row, f"enabled {row['enabled']!r} is not 0 or 1")
        interval = _clean_interval(row["interval_days"])
        checks = (
            ("sensor_type", require_code(row["sensor_type"], field="sensor type")),
            ("warn_before_days", _clean_warn(row["warn_before_days"], interval)),
            ("note", _clean_note(row["note"])),
        )
        for field, cleaned in checks:
            if cleaned != row[field]:
                raise _incoherent("rule", row, f"{field} is not canonical")
        _judge_stamps("rule", row)
    except (ValidationError, OverflowError) as exc:
        # OverflowError: an offset stamp whose UTC form falls past
        # the representable calendar is corrupt, not a raw crash.
        raise _incoherent("rule", row, str(exc)) from None
    fields = (
        "sensor_type",
        "interval_days",
        "warn_before_days",
        "note",
        "created_at",
        "created_by",
        "updated_at",
        "updated_by",
    )
    return {"id": int(row["id"]), **{f: row[f] for f in fields}, "enabled": bool(row["enabled"])}


def _present_assignment(row: sqlite3.Row) -> dict[str, Any]:
    try:
        checks = (
            ("sensor_code", require_code(row["sensor_code"], field="sensor code")),
            ("sensor_type", require_code(row["sensor_type"], field="sensor type")),
        )
        for field, cleaned in checks:
            if cleaned != row[field]:
                raise _incoherent("assignment", row, f"{field} is not canonical")
        _judge_stamps("assignment", row)
    except (ValidationError, OverflowError) as exc:
        raise _incoherent("assignment", row, str(exc)) from None
    fields = ("sensor_code", "sensor_type", "created_at", "created_by", "updated_at", "updated_by")
    return {"id": int(row["id"]), **{f: row[f] for f in fields}}
