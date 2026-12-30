"""Holiday calendar and business-day arithmetic.

A holiday is a named non-working day, global or tied to one site
(a site calendar is global entries plus its own). Recurring
holidays repeat yearly, 29 February observed on 28 February in
non-leap years; business days are days outside the stated weekend
pattern that are not holidays. The weekend pattern is the caller's
to state (``weekend_days="fri,sat"``); unstated, the named
Saturday/Sunday assumption applies and is echoed in the result.
"""

from __future__ import annotations

import calendar
import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline import audit
from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.holidays_common import (
    MAX_NAME,  # noqa: F401 - re-exported for existing importers
    MAX_NOTE,  # noqa: F401 - re-exported for existing importers
    _clean_actor,
    _clean_bool,
    _clean_note,
    _clean_site,
    _insert_holiday_entry,
    _occurrence_in_year,
    _present,
    _refuse_hostile,  # noqa: F401 - re-exported for existing importers
    _stored_date,  # noqa: F401 - re-exported for existing importers
)
from frostline.holidays_common import _clean_name as _clean_name  # noqa: PLC0414
from frostline.holidays_schema import require_holidays_schema
from frostline.timeutil import now_ts
from frostline.validation import require_date, require_pagination, require_period

MAX_COUNT_DAYS = 3662  # a little over ten years of period
MAX_SHIFT = 3660  # business days either way in one step
_SELECT = "SELECT * FROM holidays"
_KEEP: Any = object()
_audit = audit.entity_recorder("holiday", "holiday")

__all__ = [  # noqa: RUF022 - grouped by calendar, then arithmetic
    "create_holiday",
    "get_holiday",
    "list_holidays",
    "update_holiday",
    "delete_holiday",
    "is_business_day",
    "business_day_count",
    "add_business_days",
    "next_business_day",
]


def _identity(
    conn: sqlite3.Connection, holiday_date: str, name: str, site_code: str | None
) -> tuple[date, str, str]:
    day = require_date(holiday_date, field="holiday date")
    return day, _clean_name(name), _clean_site(conn, site_code)


def _entity_id(day: date, name: str, site_code: str) -> str:
    return f"{site_code or 'global'}/{day.isoformat()}/{name}"


def _occurrences_collide(
    first: date, first_recurring: bool, second: date, second_recurring: bool
) -> bool:
    """Whether two same-name entries ever fall on the same date."""
    if first_recurring and second_recurring:
        start_year = max(first.year, second.year)
        return any(
            _occurrence_in_year(first, True, year) == _occurrence_in_year(second, True, year)
            for year in range(start_year, start_year + 8)
        )
    if first_recurring:
        return _occurrence_in_year(first, True, second.year) == second
    if second_recurring:
        return _occurrence_in_year(second, True, first.year) == first
    return first == second


def _refuse_clash(
    conn: sqlite3.Connection,
    day: date,
    site_code: str,
    name: str,
    *,
    recurring: bool,
    exclude_id: int = -1,
) -> None:
    # Identity is stored date + name + site, but a recurring entry
    # also occupies its occurrence in every later year: a one-off
    # (or a second recurring entry) with the same name on an
    # occurrence date would list the same holiday twice.
    query = f"{_SELECT} WHERE site_code = ? AND name = ? COLLATE NOCASE AND id <> ?"
    for row in fetch_all(conn, query, (site_code, name, exclude_id)):
        presented = _present(row)
        stored = date.fromisoformat(presented["stored_date"])
        if _occurrences_collide(day, recurring, stored, presented["recurring"]):
            raise ConflictError(
                f"{site_code or 'global'} calendar already has {name!r} "
                f"occurring on {day.isoformat()}"
            )


def _holiday_row(conn: sqlite3.Connection, day: date, name: str, site_code: str) -> sqlite3.Row:
    query = f"{_SELECT} WHERE holiday_date = ? AND site_code = ? AND name = ? COLLATE NOCASE"
    row = fetch_one(conn, query, (day.isoformat(), site_code, name))
    if row is None:
        raise NotFoundError("holiday", _entity_id(day, name, site_code))
    return row


def _calendar_rows(conn: sqlite3.Connection, site_code: str) -> list[sqlite3.Row]:
    """Global rows plus one site's own (``""`` is the global calendar)."""
    query = f"{_SELECT} WHERE site_code IN ('', ?) ORDER BY holiday_date, name COLLATE NOCASE"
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


def create_holiday(
    conn: sqlite3.Connection,
    holiday_date: str,
    name: str,
    *,
    site_code: str | None = None,
    recurring: bool = False,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Add a holiday; no site means it applies everywhere."""
    require_holidays_schema(conn)
    day, cleaned_name, cleaned_site = _identity(conn, holiday_date, name, site_code)
    cleaned_recurring = _clean_bool(recurring, field="recurring")
    cleaned_note = _clean_note(note)
    cleaned_actor = _clean_actor(actor)
    created = now_ts()
    with transaction(conn):
        _refuse_clash(conn, day, cleaned_site, cleaned_name, recurring=cleaned_recurring)
        _insert_holiday_entry(
            conn,
            "holidays",
            "site_code",
            scope=cleaned_site,
            day=day,
            name=cleaned_name,
            recurring=cleaned_recurring,
            note=cleaned_note,
            created=created,
            actor=cleaned_actor,
        )
        entity = _entity_id(day, cleaned_name, cleaned_site)
        _audit(conn, cleaned_actor, "created", entity, {"recurring": cleaned_recurring})
        row = _holiday_row(conn, day, cleaned_name, cleaned_site)
    return _present(row)


def get_holiday(
    conn: sqlite3.Connection,
    holiday_date: str,
    name: str,
    *,
    site_code: str | None = None,
) -> dict[str, Any]:
    """One stored holiday by its stored date, name, and site."""
    require_holidays_schema(conn)
    day, cleaned_name, cleaned_site = _identity(conn, holiday_date, name, site_code)
    return _present(_holiday_row(conn, day, cleaned_name, cleaned_site))


def list_holidays(
    conn: sqlite3.Connection,
    *,
    year: int | None = None,
    site_code: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Holidays in date order; ``year`` expands recurring occurrences,
    and ``site_code`` lists that site's calendar (own plus global)."""
    require_holidays_schema(conn)
    require_pagination(limit, offset)
    if year is not None and (
        isinstance(year, bool) or not isinstance(year, int) or not 1 <= year <= 9999
    ):
        raise ValidationError(f"year must be a whole number 1-9999, got {year!r}")
    if site_code is not None:
        rows = _calendar_rows(conn, _clean_site(conn, site_code))
    else:
        rows = fetch_all(
            conn, f"{_SELECT} ORDER BY holiday_date, site_code, name COLLATE NOCASE", ()
        )
    presented: list[dict[str, Any]] = []
    for row in rows:
        if year is None:
            presented.append(_present(row))
            continue
        entry = _present(row)
        stored = date.fromisoformat(entry["stored_date"])
        occurrence = _occurrence_in_year(stored, entry["recurring"], year)
        if occurrence is not None:
            presented.append({**entry, "date": occurrence.isoformat()})
    presented.sort(key=lambda entry: (entry["date"], entry["site_code"] or "", entry["name"]))
    return presented[offset : offset + limit]


def update_holiday(
    conn: sqlite3.Connection,
    holiday_date: str,
    name: str,
    *,
    site_code: str | None = None,
    new_date: str | None = None,
    new_name: str | None = None,
    new_site_code: Any = _KEEP,
    recurring: bool | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Edit a holiday; ``None`` keeps a field, a no-op writes no audit.
    ``new_site_code=None`` makes it global; unset keeps the site."""
    require_holidays_schema(conn)
    day, cleaned_name, cleaned_site = _identity(conn, holiday_date, name, site_code)
    final_day = require_date(new_date, field="holiday date") if new_date is not None else None
    final_name = _clean_name(new_name) if new_name is not None else None
    final_site = _clean_site(conn, new_site_code) if new_site_code is not _KEEP else None
    final_recurring = _clean_bool(recurring, field="recurring") if recurring is not None else None
    final_note = _clean_note(note) if note is not None else None
    cleaned_actor = _clean_actor(actor)
    with transaction(conn):
        row = _holiday_row(conn, day, cleaned_name, cleaned_site)
        before = _present(row)
        old_values = {
            "date": before["stored_date"],
            "name": before["name"],
            "site_code": cleaned_site,
            "recurring": before["recurring"],
            "note": before["note"],
        }
        overrides = {
            "date": final_day.isoformat() if final_day else None,
            "name": final_name,
            "site_code": final_site,
            "recurring": final_recurring,
            "note": final_note,
        }
        after = {**old_values, **{k: v for k, v in overrides.items() if v is not None}}
        changed = [field for field in old_values if old_values[field] != after[field]]
        if not changed:
            return {**before, "changed": []}
        _refuse_clash(
            conn,
            date.fromisoformat(after["date"]),
            after["site_code"],
            after["name"],
            recurring=after["recurring"],
            exclude_id=int(row["id"]),
        )
        conn.execute(
            "UPDATE holidays SET holiday_date = ?, name = ?, site_code = ?, recurring = ?, "
            "note = ?, updated_at = ?, updated_by = ? WHERE id = ?",
            (
                after["date"],
                after["name"],
                after["site_code"],
                int(after["recurring"]),
                after["note"],
                now_ts(),
                cleaned_actor,
                int(row["id"]),
            ),
        )
        final_day = date.fromisoformat(after["date"])
        entity = _entity_id(final_day, after["name"], after["site_code"])
        _audit(conn, cleaned_actor, "updated", entity, {"changed": changed})
        updated = _holiday_row(conn, final_day, after["name"], after["site_code"])
    return {**_present(updated), "changed": changed}


def delete_holiday(
    conn: sqlite3.Connection,
    holiday_date: str,
    name: str,
    *,
    site_code: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Remove a holiday outright; the audit trail keeps the record."""
    require_holidays_schema(conn)
    day, cleaned_name, cleaned_site = _identity(conn, holiday_date, name, site_code)
    cleaned_actor = _clean_actor(actor)
    with transaction(conn):
        row = _holiday_row(conn, day, cleaned_name, cleaned_site)
        presented = _present(row)
        conn.execute("DELETE FROM holidays WHERE id = ?", (int(row["id"]),))
        entity = _entity_id(day, cleaned_name, cleaned_site)
        _audit(conn, cleaned_actor, "deleted", entity, {"recurring": presented["recurring"]})
    return {**presented, "deleted": True}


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
