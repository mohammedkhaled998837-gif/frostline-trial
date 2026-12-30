"""Cleaning and presentation for public-holiday import packs."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from frostline.errors import DatabaseError, ValidationError
from frostline.holidays_common import _clean_actor as _clean_holiday_actor
from frostline.holidays_common import _clean_name as _clean_holiday_name
from frostline.holidays_common import _clean_note
from frostline.timeutil import normalize_ts
from frostline.validation import (
    optional_text,
    refuse_folding_lookalikes,
    refuse_hostile_text,
    require_code,
    require_date,
)

MAX_PACK_NAME, MAX_DESCRIPTION, MAX_SOURCE = 120, 500, 200


def clean_actor(actor: str | None) -> str:
    """Actor judged before any mutation; lookalikes cannot shadow."""
    if isinstance(actor, str):
        refuse_folding_lookalikes(actor, field="actor")
    return _clean_holiday_actor(actor)


def _clean_pack_name(value: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"pack name must be text, got {value!r}")
    refuse_hostile_text(value, field="pack name", refuse_invisible=True)
    refuse_folding_lookalikes(value, field="pack name")
    cleaned = " ".join(value.split())
    if not cleaned or len(cleaned) > MAX_PACK_NAME:
        raise ValidationError(f"pack name must be 1-{MAX_PACK_NAME} characters")
    return cleaned


def _clean_optional(value: str | None, *, field: str, max_length: int) -> str:
    cleaned = optional_text(value, field=field, max_length=max_length)
    refuse_hostile_text(cleaned, field=field, refuse_invisible=True)
    refuse_folding_lookalikes(cleaned, field=field)
    return cleaned


def _clean_description(value: str | None) -> str:
    return _clean_optional(value, field="pack description", max_length=MAX_DESCRIPTION)


def _clean_source(value: str | None) -> str:
    return _clean_optional(value, field="pack source", max_length=MAX_SOURCE)


def _incoherent(row: sqlite3.Row, label: str, reason: str) -> DatabaseError:
    return DatabaseError(f"{label} row {row['id']} is incoherent: {reason}")


def _judge_stamps(row: sqlite3.Row, *, label: str) -> None:
    """Fail closed on a stored row whose stamps/actors are not canonical."""
    for field in ("created_by", "updated_by"):
        if not row[field] or clean_actor(row[field]) != row[field]:
            raise _incoherent(row, label, f"{field} is not canonical")
    stamps = {}
    for field in ("created_at", "updated_at"):
        value = row[field]
        if not isinstance(value, str) or normalize_ts(value, field=field) != value:
            raise _incoherent(row, label, f"{field} is not canonical")
        stamps[field] = value
    if stamps["updated_at"] < stamps["created_at"]:
        raise _incoherent(row, label, "updated_at is before created_at")


def _judge_fields(
    row: sqlite3.Row, label: str, checks: tuple[tuple[str, Callable[[], str]], ...]
) -> None:
    """Each stored field must already equal its cleaned form.

    Cleaners arrive as callables so a corrupt stored value is judged
    inside the guard and surfaces as incoherent, not as the raw
    validation error the cleaner raises for operator input.
    """
    try:
        for field, clean in checks:
            if clean() != row[field]:
                raise _incoherent(row, label, f"{field} is not canonical")
        _judge_stamps(row, label=label)
    except ValidationError as exc:
        raise _incoherent(row, label, str(exc)) from None


def _stamp_fields(row: sqlite3.Row) -> dict[str, Any]:
    return {field: row[field] for field in ("created_at", "created_by", "updated_at", "updated_by")}


def _present_pack(row: sqlite3.Row, *, entry_count: int) -> dict[str, Any]:
    _judge_fields(
        row,
        "holiday pack",
        (
            ("code", lambda: require_code(row["code"], field="pack code")),
            ("name", lambda: _clean_pack_name(row["name"])),
            ("description", lambda: _clean_description(row["description"])),
            ("source", lambda: _clean_source(row["source"])),
        ),
    )
    shown = {field: row[field] for field in ("code", "name", "description", "source")}
    return {"id": int(row["id"]), **shown, "entry_count": entry_count, **_stamp_fields(row)}


def _present_entry(row: sqlite3.Row) -> dict[str, Any]:
    if type(row["recurring"]) is not int or row["recurring"] not in (0, 1):
        raise _incoherent(row, "holiday pack entry", "recurring flag is not 0 or 1")
    _judge_fields(
        row,
        "holiday pack entry",
        (
            ("pack_code", lambda: require_code(row["pack_code"], field="pack code")),
            (
                "holiday_date",
                lambda: require_date(str(row["holiday_date"]), field="holiday date").isoformat(),
            ),
            ("name", lambda: _clean_holiday_name(row["name"])),
            ("note", lambda: _clean_note(row["note"])),
        ),
    )
    return {
        "id": int(row["id"]),
        "pack_code": row["pack_code"],
        "date": row["holiday_date"],
        "name": row["name"],
        "recurring": bool(row["recurring"]),
        "note": row["note"],
        **_stamp_fields(row),
    }
