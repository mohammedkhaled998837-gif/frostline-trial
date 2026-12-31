"""Business-day arithmetic over the holiday calendar.

Business days are days outside the stated weekend pattern that are
not holidays on the calendar being judged (a site calendar is global
entries plus its own). The weekend pattern is the caller's to state
(``weekend_days="fri,sat"``); unstated, the named Saturday/Sunday
assumption applies and is echoed in the result. The public names are
re-exported from :mod:`frostline.holidays`, which owns the calendar
mutations.
"""

from __future__ import annotations

import calendar
import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.db import fetch_all
from frostline.errors import ValidationError
from frostline.holidays_common import (
    _clean_bool,
    _clean_site,
    _occurrence_in_year,
    _present,
)
from frostline.holidays_schema import require_holidays_schema
from frostline.validation import require_date, require_period

MAX_COUNT_DAYS = 3662  # a little over ten years of period
MAX_SHIFT = 3660  # business days either way in one step


def _calendar_rows(conn: sqlite3.Connection, site_code: str) -> list[sqlite3.Row]:
    """Global rows plus one site's own (``""`` is the global calendar)."""
    query = (
        "SELECT * FROM holidays WHERE site_code IN ('', ?) "
        "ORDER BY holiday_date, name COLLATE NOCASE"
    )
    return fetch_all(conn, query, (site_code,))


def _holidays_on(conn: sqlite3.Connection, day: date, site_code: str) -> list[dict[str, Any]]:
    found = []
    for row in _calendar_rows(conn, site_code):
        # Every calendar row is judged, not only matching ones: a
        # corrupt entry must not silently drop out of the answer.
        presented = _present(row)
        stored = date.fromisoformat(presented["stored_date"])
        if _occurrence_in_year(stored, presented["recurring"], day.year) == day:
            found.append({**presented, "date": day.isoformat()})
    return found


def _holiday_dates(conn: sqlite3.Connection, start: date, end: date, site_code: str) -> set[date]:
    """Every holiday date in the inclusive range for one calendar."""
    found: set[date] = set()
    for row in _calendar_rows(conn, site_code):
        presented = _present(row)
        stored = date.fromisoformat(presented["stored_date"])
        for year in range(start.year, end.year + 1):
            occurrence = _occurrence_in_year(stored, presented["recurring"], year)
            if occurrence is not None and start <= occurrence <= end:
                found.add(occurrence)
    return found


# The named weekend assumption, used only when the caller states
# no pattern of their own and echoed as ``weekend_pattern`` in
# every result so a reader can see which weekend judged the day.
# Sites whose weekend falls elsewhere (Friday/Saturday, say) state
# it per call, e.g. ``weekend_days="fri,sat"``.
DEFAULT_WEEKEND_DAYS = (5, 6)  # Saturday, Sunday


def _clean_weekend_days(weekend_days: str | None) -> tuple[int, ...]:
    """Judge a stated weekend pattern; ``None`` is the named default."""
    if weekend_days is None:
        return DEFAULT_WEEKEND_DAYS
    if not isinstance(weekend_days, str):
        raise ValidationError(
            f"weekend_days must be day names like 'fri,sat', got {weekend_days!r}"
        )
    text = weekend_days.strip().lower()
    if text in ("", "none"):
        return ()
    names = {name.lower(): index for index, name in enumerate(calendar.day_name)} | {
        name.lower(): index for index, name in enumerate(calendar.day_abbr)
    }
    chosen: list[int] = []
    for part in text.split(","):
        token = part.strip()
        if token not in names:
            raise ValidationError(
                f"weekend_days {token!r} is not a weekday name; state days like 'fri,sat' or 'none'"
            )
        if names[token] in chosen:
            raise ValidationError(f"weekend_days states {token!r} twice")
        chosen.append(names[token])
    if len(chosen) == 7:
        raise ValidationError("weekend_days cannot cover every day; no business day would remain")
    return tuple(sorted(chosen))


def _weekend_pattern(weekend: tuple[int, ...]) -> list[str]:
    return [calendar.day_name[index] for index in weekend]


def is_business_day(
    conn: sqlite3.Connection,
    day: str,
    *,
    site_code: str | None = None,
    weekend_days: str | None = None,
) -> dict[str, Any]:
    """Whether one date is a working day on a site's calendar."""
    require_holidays_schema(conn)
    parsed = require_date(day, field="date")
    cleaned_site = _clean_site(conn, site_code)
    weekend_pattern = _clean_weekend_days(weekend_days)
    holidays = _holidays_on(conn, parsed, cleaned_site)
    weekend = parsed.weekday() in weekend_pattern
    return {
        "date": parsed.isoformat(),
        "weekday": calendar.day_name[parsed.weekday()],
        "site_code": cleaned_site or None,
        "weekend_pattern": _weekend_pattern(weekend_pattern),
        "is_weekend": weekend,
        "is_holiday": bool(holidays),
        "is_business_day": not weekend and not holidays,
        "holidays": holidays,
    }


def business_day_count(
    conn: sqlite3.Connection,
    period_start: str,
    period_end: str,
    *,
    site_code: str | None = None,
    weekend_days: str | None = None,
) -> dict[str, Any]:
    """Business days in an inclusive period on a site's calendar."""
    require_holidays_schema(conn)
    start, end = require_period(period_start, period_end, max_days=MAX_COUNT_DAYS)
    cleaned_site = _clean_site(conn, site_code)
    weekend_pattern = _clean_weekend_days(weekend_days)
    holiday_dates = _holiday_dates(conn, start, end, cleaned_site)
    total = (end - start).days + 1
    weekends = 0
    holidays = 0
    cursor = start
    while cursor <= end:
        if cursor.weekday() in weekend_pattern:
            weekends += 1
        elif cursor in holiday_dates:
            holidays += 1
        cursor += timedelta(days=1)
    return {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "site_code": cleaned_site or None,
        "weekend_pattern": _weekend_pattern(weekend_pattern),
        "calendar_days": total,
        "weekend_days": weekends,
        "holiday_days": holidays,
        "business_days": total - weekends - holidays,
    }


def add_business_days(
    conn: sqlite3.Connection,
    day: str,
    days: int,
    *,
    site_code: str | None = None,
    weekend_days: str | None = None,
) -> dict[str, Any]:
    """The date ``days`` business days from ``day`` (either direction);
    the start is never counted and a zero shift returns it unchanged."""
    require_holidays_schema(conn)
    start = require_date(day, field="date")
    if isinstance(days, bool) or not isinstance(days, int) or abs(days) > MAX_SHIFT:
        raise ValidationError(f"days must be a whole number -{MAX_SHIFT} to {MAX_SHIFT}")
    cleaned_site = _clean_site(conn, site_code)
    weekend_pattern = _clean_weekend_days(weekend_days)
    step = 1 if days > 0 else -1

    def clamped(day: date, delta: timedelta) -> date:
        try:
            return day + delta
        except OverflowError:
            return date.max if delta.days > 0 else date.min

    # The holiday window is clamped to the calendar (a step in from
    # either edge still lands inside it) and expanded as the cursor
    # walks, so a dense holiday cluster cannot outrun the look-ahead.
    span = timedelta(days=abs(days) * 2 + 370)
    window_start, window_end = clamped(start, -span), clamped(start, span)
    holiday_dates = _holiday_dates(conn, window_start, window_end, cleaned_site) if days else set()
    remaining, cursor, walked = abs(days), start, 0
    while remaining:
        walked += 1
        if walked > 36_600:
            # A calendar that closes every weekday (recurring entries
            # for the whole year) has no next business day to find.
            raise ValidationError("no business day within a century of the start date")
        try:
            cursor += timedelta(days=step)
        except OverflowError:
            raise ValidationError("result is outside the calendar") from None
        if not window_start <= cursor <= window_end:
            chunk = timedelta(days=370)
            low = cursor if step > 0 else clamped(cursor, -chunk)
            high = clamped(cursor, chunk) if step > 0 else cursor
            holiday_dates |= _holiday_dates(conn, low, high, cleaned_site)
            window_start, window_end = min(window_start, low), max(window_end, high)
        if cursor.weekday() not in weekend_pattern and cursor not in holiday_dates:
            remaining -= 1
    return {
        "start_date": start.isoformat(),
        "days": days,
        "site_code": cleaned_site or None,
        "weekend_pattern": _weekend_pattern(weekend_pattern),
        "result_date": cursor.isoformat(),
    }


def next_business_day(
    conn: sqlite3.Connection,
    day: str,
    *,
    site_code: str | None = None,
    weekend_days: str | None = None,
    inclusive: bool = False,
) -> dict[str, Any]:
    """The next business day after ``day`` (or ``day`` itself if asked)."""
    require_holidays_schema(conn)
    start = require_date(day, field="date")
    cleaned_inclusive = _clean_bool(inclusive, field="inclusive")
    weekend_pattern = _clean_weekend_days(weekend_days)
    if (
        cleaned_inclusive
        and is_business_day(conn, day, site_code=site_code, weekend_days=weekend_days)[
            "is_business_day"
        ]
    ):
        result = start
    else:
        shifted = add_business_days(conn, day, 1, site_code=site_code, weekend_days=weekend_days)
        result = date.fromisoformat(shifted["result_date"])
    return {
        "date": start.isoformat(),
        "site_code": _clean_site(conn, site_code) or None,
        "weekend_pattern": _weekend_pattern(weekend_pattern),
        "inclusive": cleaned_inclusive,
        "next_business_day": result.isoformat(),
    }
