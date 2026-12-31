"""Shared cleaning and presentation for the holiday calendar.

The service in :mod:`frostline.holidays` owns the mutations and
:mod:`frostline.holidays_business_days` the arithmetic; the shapes
every entry point must agree on live here once: how a name, note, or
actor is cleaned before it is stored, when a recurring holiday
occurs in a given year, how a stored row is judged and presented,
and how a stamped holiday-shaped row is inserted. Presentation
fails closed: a row whose stored name,
note, site, stamps, or actors are not in the canonical form the
service writes raises a typed :class:`DatabaseError` instead of
quietly presenting a holiday that its own identity lookup could
never find.
"""

from __future__ import annotations

import calendar
import sqlite3
from datetime import date
from typing import Any

from frostline.errors import DatabaseError, ValidationError
from frostline.schema_common import tables_present
from frostline.sites_common import require_site
from frostline.timeutil import normalize_ts
from frostline.validation import (
    actor_name,
    optional_text,
    refuse_folding_lookalikes,
    refuse_hostile_text,
    require_code,
    require_date,
)

MAX_NAME, MAX_NOTE = 120, 500


def _refuse_hostile(value: str, *, field: str) -> None:
    # Bidi overrides, marks, and invisible characters can make one
    # name render as another; they are never legitimate here.
    refuse_hostile_text(value, field=field, refuse_invisible=True)


def _clean_name(value: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"holiday name must be text, got {value!r}")
    _refuse_hostile(value, field="holiday name")
    # The name is half the identity and matching is ASCII
    # case-insensitive only, so a lookalike that folds onto ASCII
    # would shadow the real entry while looking identical.
    refuse_folding_lookalikes(value, field="holiday name")
    cleaned = " ".join(value.split())
    if not cleaned or len(cleaned) > MAX_NAME:
        raise ValidationError(f"holiday name must be 1-{MAX_NAME} characters")
    return cleaned


def _clean_site(conn: sqlite3.Connection, site_code: str | None) -> str:
    """Canonical site code (``""`` is global); a named site must exist."""
    if site_code is None:
        return ""
    cleaned = require_code(site_code, field="site code")
    if tables_present(conn, ("sites",)):
        require_site(conn, cleaned)
    return cleaned


def _clean_note(value: str | None) -> str:
    cleaned = optional_text(value, field="holiday note", max_length=MAX_NOTE)
    _refuse_hostile(cleaned, field="holiday note")
    return cleaned


def _clean_actor(actor: str | None) -> str:
    if actor is not None:
        if not isinstance(actor, str):
            raise ValidationError(f"actor must be text, got {actor!r}")
        _refuse_hostile(actor, field="actor")
    return actor_name(actor)


def _clean_bool(value: bool, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false, got {value!r}")
    return value


def _occurrence_in_year(stored: date, recurring: bool, year: int) -> date | None:
    """The date a stored holiday falls on in ``year``, if any."""
    if year < stored.year or (not recurring and year != stored.year):
        return None
    day = stored.day
    if stored.month == 2 and day == 29 and not calendar.isleap(year):
        day = 28
    return date(year, stored.month, day)


def _stored_date(row: sqlite3.Row) -> date:
    """A stored holiday date, failing closed when the row is corrupt."""
    try:
        stored = require_date(str(row["holiday_date"]), field="holiday date")
    except ValidationError as exc:
        raise DatabaseError(f"holiday row {row['id']} is incoherent: {exc}") from None
    if stored.isoformat() != row["holiday_date"]:
        raise DatabaseError(
            f"holiday row {row['id']} is incoherent: "
            f"stored date {row['holiday_date']!r} is not canonical"
        )
    return stored


def _present(row: sqlite3.Row, *, occurrence: date | None = None) -> dict[str, Any]:
    def incoherent(reason: str) -> DatabaseError:
        return DatabaseError(f"holiday row {row['id']} is incoherent: {reason}")

    if type(row["recurring"]) is not int or row["recurring"] not in (0, 1):
        raise incoherent(f"recurring flag {row['recurring']!r} is not 0 or 1")
    stored = _stored_date(row)
    site_code = row["site_code"]
    try:
        name = _clean_name(row["name"])
        if name != row["name"]:
            raise incoherent(f"name {row['name']!r} is not canonical")
        if _clean_note(row["note"]) != row["note"]:
            raise incoherent("note is not canonical")
        if not isinstance(site_code, str) or (
            site_code and require_code(site_code, field="site code") != site_code
        ):
            raise incoherent(f"site code {site_code!r} is not canonical")
        for field in ("created_by", "updated_by"):
            if not row[field] or _clean_actor(row[field]) != row[field]:
                raise incoherent(f"stored {field} {row[field]!r} is not canonical")
        stamps = {}
        for field in ("created_at", "updated_at"):
            value = row[field]
            if not isinstance(value, str) or normalize_ts(value, field=field) != value:
                raise incoherent(f"stored {field} {value!r} is not a canonical timestamp")
            stamps[field] = value
        if stamps["updated_at"] < stamps["created_at"]:
            raise incoherent("updated_at is before created_at")
    except ValidationError as exc:
        raise incoherent(str(exc)) from None
    shown = occurrence if occurrence is not None else stored
    return {
        "id": int(row["id"]),
        "date": shown.isoformat(),
        "stored_date": stored.isoformat(),
        "name": name,
        "site_code": site_code or None,
        "recurring": bool(row["recurring"]),
        "note": row["note"],
        "created_at": row["created_at"],
        "created_by": row["created_by"],
        "updated_at": row["updated_at"],
        "updated_by": row["updated_by"],
    }


def _insert_holiday_entry(
    conn: sqlite3.Connection,
    table: str,
    scope_column: str,
    *,
    scope: str,
    day: date,
    name: str,
    recurring: bool,
    note: str,
    created: str,
    actor: str,
) -> None:
    """Insert one stamped holiday-shaped row (calendar or pack entry);
    ``table``/``scope_column`` are internal constants, never operator input."""
    conn.execute(
        f"INSERT INTO {table} ({scope_column}, holiday_date, name, recurring, note, "  # noqa: S608
        "created_at, created_by, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (scope, day.isoformat(), name, int(recurring), note, created, actor, created, actor),
    )
