"""Cleaning for dock door blackout windows.

The shared door-window presentation shape lives in
:mod:`frostline.blackout_common`, bound there to the blackout
reason, fields, and cancellation stamps kept here. Every stored
row is judged fail-closed before it is shown or acted on.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from frostline.errors import DatabaseError, ValidationError
from frostline.holidaypack_common import clean_actor
from frostline.timeutil import format_ts, normalize_ts, parse_ts
from frostline.validation import refuse_folding_lookalikes, refuse_hostile_text

MAX_REASON = 200
MAX_WINDOW_DAYS = 366
STATUSES: tuple[str, ...] = ("active", "cancelled")


def _clean_reason(value: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"blackout reason must be text, got {value!r}")
    refuse_hostile_text(value, field="blackout reason", refuse_invisible=True)
    refuse_folding_lookalikes(value, field="blackout reason")
    cleaned = " ".join(value.split())
    if not cleaned or len(cleaned) > MAX_REASON:
        raise ValidationError(f"blackout reason must be 1-{MAX_REASON} characters")
    return cleaned


def _clean_moment(value: str, *, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be an ISO 8601 timestamp, got {value!r}")
    try:
        parsed = parse_ts(value, field=field)
    except OverflowError:
        raise ValidationError(
            f"{field} is outside the representable calendar, got {value!r}"
        ) from None
    if parsed.microsecond:
        raise ValidationError(f"{field} must be a whole second, got {value!r}")
    return format_ts(parsed)


def _incoherent(row: sqlite3.Row, reason: str) -> DatabaseError:
    return DatabaseError(f"dock door blackout row {row['id']} is incoherent: {reason}")


def _judge_creation_stamps(
    row: sqlite3.Row, incoherent: Callable[[sqlite3.Row, str], DatabaseError]
) -> dict[str, str]:
    """Created/updated actors and stamps, canonical and in order.

    Shared by the door-window domains (blackouts, maintenance);
    each keeps its own closing-stamp story on top of these.
    """
    for field in ("created_by", "updated_by"):
        if not row[field] or clean_actor(row[field]) != row[field]:
            raise incoherent(row, f"{field} is not canonical")
    stamps: dict[str, str] = {}
    for field in ("created_at", "updated_at"):
        value = row[field]
        if not isinstance(value, str) or normalize_ts(value, field=field) != value:
            raise incoherent(row, f"{field} is not canonical")
        stamps[field] = value
    if stamps["updated_at"] < stamps["created_at"]:
        raise incoherent(row, "updated_at is before created_at")
    return stamps
