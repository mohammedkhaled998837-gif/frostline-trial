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

import sqlite3
from datetime import date
from typing import Any

from frostline import audit
from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.holidays_business_days import DEFAULT_WEEKEND_DAYS as DEFAULT_WEEKEND_DAYS  # noqa: PLC0414 - explicit re-export
from frostline.holidays_business_days import MAX_COUNT_DAYS as MAX_COUNT_DAYS  # noqa: PLC0414 - explicit re-export
from frostline.holidays_business_days import MAX_SHIFT as MAX_SHIFT  # noqa: PLC0414 - explicit re-export
from frostline.holidays_business_days import (
    _calendar_rows,
    add_business_days,
    business_day_count,
    is_business_day,
    next_business_day,
)
from frostline.holidays_business_days import _clean_weekend_days as _clean_weekend_days  # noqa: PLC0414 - explicit re-export
from frostline.holidays_business_days import _holiday_dates as _holiday_dates  # noqa: PLC0414 - explicit re-export
from frostline.holidays_business_days import _holidays_on as _holidays_on  # noqa: PLC0414 - explicit re-export
from frostline.holidays_business_days import _weekend_pattern as _weekend_pattern  # noqa: PLC0414 - explicit re-export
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
from frostline.validation import require_date, require_pagination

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
