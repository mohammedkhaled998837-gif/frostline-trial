"""Schedule arithmetic for report subscriptions.

The pure half of the domain: the vocabularies (report kinds,
cadences, formats), validation of the cadence parameters as a set,
and the two computations everything else rests on -- the next due
moment strictly after a given moment, and the period a run due on
a given date covers. No database access here, so the calendar
edges (month-end clamping, leap years, the end of the calendar)
are testable in isolation. ``report_subscriptions`` re-exports the
public names so callers have one import.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta, timezone

from frostline.errors import ValidationError
from frostline.validation import require_choice, require_int_range

UTC = timezone.utc

REPORT_KINDS: tuple[str, ...] = (
    "dashboard",
    "occupancy",
    "compliance",
    "throughput",
    "statement",
    "valuation",
)
CADENCES: tuple[str, ...] = ("daily", "weekly", "monthly")
FORMATS: tuple[str, ...] = ("json", "csv")
SUBSCRIPTION_STATUSES: tuple[str, ...] = ("active", "paused")
MAX_RECIPIENTS = 20


def clean_send_time(value: object) -> time:
    """A UTC ``HH:MM`` wall time, judged strictly.

    Zero-padded ASCII only: ``6:00``, ``06:000``, and unicode
    digits are refused rather than folded into a schedule the
    operator did not quite write.
    """
    if not isinstance(value, str):
        raise ValidationError(f"send_time must be text like 06:00, got {value!r}")
    cleaned = value.strip()
    parts = cleaned.split(":")
    if (
        len(parts) != 2
        or len(parts[0]) != 2
        or len(parts[1]) != 2
        or not cleaned.replace(":", "").isascii()
        or not parts[0].isdigit()
        or not parts[1].isdigit()
    ):
        raise ValidationError(f"send_time must be HH:MM in UTC, got {value!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        raise ValidationError(f"send_time must be HH:MM in UTC, got {value!r}")
    return time(hour, minute)


def clean_schedule(
    cadence: str, weekday: int | None, day_of_month: int | None
) -> tuple[int | None, int | None]:
    """Judge the cadence parameters as a set, not one by one."""
    if cadence == "daily":
        if weekday is not None or day_of_month is not None:
            raise ValidationError("a daily subscription takes neither weekday nor day_of_month")
        return None, None
    if cadence == "weekly":
        if day_of_month is not None:
            raise ValidationError("a weekly subscription takes weekday, not day_of_month")
        if weekday is None:
            raise ValidationError("a weekly subscription needs a weekday (0=Monday .. 6=Sunday)")
        return require_int_range(weekday, field="weekday", minimum=0, maximum=6), None
    if weekday is not None:
        raise ValidationError("a monthly subscription takes day_of_month, not weekday")
    if day_of_month is None:
        raise ValidationError("a monthly subscription needs a day_of_month (1-31)")
    return None, require_int_range(day_of_month, field="day_of_month", minimum=1, maximum=31)


def _monthly_candidate(year: int, month: int, day_of_month: int, send: time) -> datetime:
    day = min(day_of_month, calendar.monthrange(year, month)[1])
    return datetime(year, month, day, send.hour, send.minute, tzinfo=UTC)


def next_due_after(
    cadence: str,
    *,
    after: datetime,
    send_time: str = "06:00",
    weekday: int | None = None,
    day_of_month: int | None = None,
) -> datetime:
    """The first scheduled moment strictly after ``after`` (aware UTC)."""
    cleaned_cadence = require_choice(cadence, CADENCES, field="cadence")
    send = clean_send_time(send_time)
    clean_weekday, clean_day = clean_schedule(cleaned_cadence, weekday, day_of_month)
    if not isinstance(after, datetime) or after.tzinfo is None:
        raise ValidationError("after must be a timezone-aware datetime")
    moment = after.astimezone(UTC)
    try:
        if cleaned_cadence == "daily":
            candidate = datetime.combine(moment.date(), send, tzinfo=UTC)
            if candidate <= moment:
                candidate += timedelta(days=1)
        elif cleaned_cadence == "weekly":
            if clean_weekday is None:  # judged by clean_schedule
                raise ValidationError("a weekly schedule needs a weekday")
            ahead = (clean_weekday - moment.weekday()) % 7
            candidate = datetime.combine(moment.date() + timedelta(days=ahead), send, tzinfo=UTC)
            if candidate <= moment:
                candidate += timedelta(days=7)
        else:
            if clean_day is None:  # judged by clean_schedule
                raise ValidationError("a monthly schedule needs a day_of_month")
            candidate = _monthly_candidate(moment.year, moment.month, clean_day, send)
            if candidate <= moment:
                year, month = (
                    (moment.year + 1, 1)
                    if moment.month == 12
                    else (
                        moment.year,
                        moment.month + 1,
                    )
                )
                candidate = _monthly_candidate(year, month, clean_day, send)
    except (OverflowError, ValueError):
        raise ValidationError("the next due moment runs past the calendar") from None
    return candidate


def period_for_due(
    cadence: str, due_date: date, *, day_of_month: int | None = None
) -> tuple[date, date]:
    """The period a run due on ``due_date`` covers, ignoring history.

    The period ends the day before the due date and starts one
    cadence earlier; ``mark_run`` stretches the start back to the
    previous run when a run is marked late.
    """
    cleaned_cadence = require_choice(cadence, CADENCES, field="cadence")
    if isinstance(due_date, datetime) or not isinstance(due_date, date):
        raise ValidationError(f"due_date must be a date, got {due_date!r}")
    clean_day: int | None = None
    if cleaned_cadence == "monthly":
        if day_of_month is None:
            raise ValidationError("a monthly period needs the subscription's day_of_month")
        clean_day = require_int_range(day_of_month, field="day_of_month", minimum=1, maximum=31)
    elif day_of_month is not None:
        raise ValidationError(
            f"a {cleaned_cadence} period takes no day_of_month, got {day_of_month!r}"
        )
    try:
        end = due_date - timedelta(days=1)
        if cleaned_cadence == "daily":
            start = end
        elif cleaned_cadence == "weekly":
            start = end - timedelta(days=6)
        else:
            if clean_day is None:  # judged above for monthly
                raise ValidationError("a monthly period needs the subscription's day_of_month")
            year, month = (
                (due_date.year - 1, 12)
                if due_date.month == 1
                else (
                    due_date.year,
                    due_date.month - 1,
                )
            )
            start = date(year, month, min(clean_day, calendar.monthrange(year, month)[1]))
    except (OverflowError, ValueError):
        raise ValidationError("the covered period runs past the calendar") from None
    return start, end
