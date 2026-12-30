"""Public-holiday import packs.

A pack is a named set of holiday dates kept apart from the live
calendar: an operator records a published calendar once (a country's
public holidays for a year, a regional shutdown list), reviews it,
then applies it to the global calendar or to one site. Applying
copies entries into the holiday calendar; entries already there
identically are skipped, entries that clash with a different stored
holiday are reported and left alone, and nothing is ever
overwritten. Editing or deleting a pack afterwards changes no
calendar -- applied holidays live their own life from then on.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import audit, holidays
from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import ConflictError, DatabaseError, NotFoundError, ValidationError
from frostline.holidaypack_common import (
    _clean_description,
    _clean_pack_name,
    _clean_source,
    _present_entry,
    _present_pack,
)
from frostline.holidaypack_common import clean_actor as _clean_actor
from frostline.holidaypack_schema import require_holidaypack_schema
from frostline.holidays import _occurrences_collide
from frostline.holidays_common import _clean_bool, _clean_note, _clean_site, _insert_holiday_entry
from frostline.holidays_common import _clean_name as _clean_holiday_name
from frostline.holidays_common import _present as _present_holiday
from frostline.holidays_schema import require_holidays_schema
from frostline.timeutil import creation_stamps, now_ts
from frostline.validation import require_code, require_date, require_pagination

_PACK_SELECT = "SELECT * FROM holiday_packs"
_ENTRY_SELECT = "SELECT * FROM holiday_pack_entries"
_audit = audit.entity_recorder("holiday_pack", "holiday_pack")

__all__ = [
    "add_entry",
    "apply_pack",
    "create_pack",
    "delete_pack",
    "get_pack",
    "list_entries",
    "list_packs",
    "remove_entry",
    "update_pack",
]


def _entry_rows(conn: sqlite3.Connection, code: str) -> list[sqlite3.Row]:
    query = (
        f"{_ENTRY_SELECT} WHERE pack_code = ? COLLATE NOCASE "
        "ORDER BY holiday_date, name COLLATE NOCASE"
    )
    return fetch_all(conn, query, (code,))


def _pack_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    rows = fetch_all(conn, f"{_PACK_SELECT} WHERE code = ? COLLATE NOCASE", (code,))
    if not rows:
        raise NotFoundError("holiday pack", code)
    if len(rows) > 1:
        raise DatabaseError(f"holiday pack {code} is incoherent: duplicate identity rows")
    return rows[0]


def _entries(conn: sqlite3.Connection, code: str) -> list[dict[str, Any]]:
    """Presented entries, judged as a set: no twins, no collisions.

    Identity matching is case-folded, which the unique index (ASCII
    NOCASE only) cannot enforce for non-ASCII names, and a
    hand-restored pack could hold entries whose occurrences collide
    even though ``add_entry`` refuses to create that shape.
    """
    entries = [_present_entry(row) for row in _entry_rows(conn, code)]
    for index, entry in enumerate(entries):
        for other in entries[index + 1 :]:
            if entry["name"].casefold() != other["name"].casefold():
                continue
            if _occurrences_collide(
                date.fromisoformat(entry["date"]),
                entry["recurring"],
                date.fromisoformat(other["date"]),
                other["recurring"],
            ):
                raise DatabaseError(
                    f"holiday pack {code} is incoherent: duplicate or colliding "
                    f"entries for {entry['name']!r}"
                )
    return entries


def _shown_pack(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    entries = _entries(conn, str(row["code"]))
    shown = _present_pack(row, entry_count=len(entries))
    return {**shown, "entries": entries}


def create_pack(
    conn: sqlite3.Connection,
    code: str,
    name: str,
    *,
    description: str = "",
    source: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Define an empty pack; no calendar changes until it is applied."""
    require_holidaypack_schema(conn)
    cleaned_code = require_code(code, field="pack code")
    cleaned_name = _clean_pack_name(name)
    cleaned_description = _clean_description(description)
    cleaned_source = _clean_source(source)
    cleaned_actor = _clean_actor(actor)
    created = now_ts()
    with transaction(conn):
        existing = fetch_all(conn, f"{_PACK_SELECT} WHERE code = ? COLLATE NOCASE", (cleaned_code,))
        if len(existing) > 1:
            raise DatabaseError(
                f"holiday pack {cleaned_code} is incoherent: duplicate identity rows"
            )
        if existing:
            raise ConflictError(f"holiday pack {cleaned_code} already exists")
        if _entry_rows(conn, cleaned_code):
            # Orphan entries are never silently adopted by a new pack.
            raise DatabaseError(
                f"holiday pack {cleaned_code} is incoherent: entries without a pack"
            )
        conn.execute(
            "INSERT INTO holiday_packs (code, name, description, source, "
            "created_at, created_by, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned_code,
                cleaned_name,
                cleaned_description,
                cleaned_source,
                *creation_stamps(created, cleaned_actor),
            ),
        )
        _audit(conn, cleaned_actor, "created", cleaned_code, {"name": cleaned_name})
        row = _pack_row(conn, cleaned_code)
    return _shown_pack(conn, row)


def get_pack(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    """One pack with its entries in date order."""
    require_holidaypack_schema(conn)
    return _shown_pack(conn, _pack_row(conn, require_code(code, field="pack code")))


def list_packs(
    conn: sqlite3.Connection, *, limit: int = 200, offset: int = 0
) -> list[dict[str, Any]]:
    """Packs in code order, each with its entry count (no entries)."""
    require_holidaypack_schema(conn)
    require_pagination(limit, offset)
    rows = fetch_all(conn, f"{_PACK_SELECT} ORDER BY code COLLATE NOCASE", ())
    codes = [str(row["code"]).casefold() for row in rows]
    if len(set(codes)) != len(codes):
        raise DatabaseError("holiday packs are incoherent: duplicate identity rows")
    shown = [_present_pack(row, entry_count=len(_entries(conn, str(row["code"])))) for row in rows]
    return shown[offset : offset + limit]


def update_pack(
    conn: sqlite3.Connection,
    code: str,
    *,
    name: str | None = None,
    description: str | None = None,
    source: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Edit pack wording; ``None`` keeps a field, a no-op writes no audit."""
    require_holidaypack_schema(conn)
    cleaned_code = require_code(code, field="pack code")
    overrides = {
        "name": _clean_pack_name(name) if name is not None else None,
        "description": _clean_description(description) if description is not None else None,
        "source": _clean_source(source) if source is not None else None,
    }
    cleaned_actor = _clean_actor(actor)
    with transaction(conn):
        row = _pack_row(conn, cleaned_code)
        before = _present_pack(row, entry_count=len(_entries(conn, cleaned_code)))
        after = {**before, **{key: value for key, value in overrides.items() if value is not None}}
        changed = [field for field in overrides if before[field] != after[field]]
        if not changed:
            return {**_shown_pack(conn, row), "changed": []}
        conn.execute(
            "UPDATE holiday_packs SET name = ?, description = ?, source = ?, "
            "updated_at = ?, updated_by = ? WHERE id = ?",
            (
                after["name"],
                after["description"],
                after["source"],
                now_ts(),
                cleaned_actor,
                int(row["id"]),
            ),
        )
        _audit(conn, cleaned_actor, "updated", cleaned_code, {"changed": changed})
        updated = _pack_row(conn, cleaned_code)
    return {**_shown_pack(conn, updated), "changed": changed}


def delete_pack(conn: sqlite3.Connection, code: str, *, actor: str | None = None) -> dict[str, Any]:
    """Delete a pack and its entries; applied holidays stay in the calendar."""
    require_holidaypack_schema(conn)
    cleaned_code = require_code(code, field="pack code")
    cleaned_actor = _clean_actor(actor)
    with transaction(conn):
        row = _pack_row(conn, cleaned_code)
        shown = _shown_pack(conn, row)
        conn.execute(
            "DELETE FROM holiday_pack_entries WHERE pack_code = ? COLLATE NOCASE", (cleaned_code,)
        )
        conn.execute("DELETE FROM holiday_packs WHERE id = ?", (int(row["id"]),))
        _audit(conn, cleaned_actor, "deleted", cleaned_code, {"entries": shown["entry_count"]})
    return {**shown, "deleted": True}


def add_entry(
    conn: sqlite3.Connection,
    code: str,
    holiday_date: str,
    name: str,
    *,
    recurring: bool = False,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Add one dated entry to a pack (the calendar is untouched)."""
    require_holidaypack_schema(conn)
    cleaned_code = require_code(code, field="pack code")
    day = require_date(holiday_date, field="holiday date")
    cleaned_name = _clean_holiday_name(name)
    cleaned_recurring = _clean_bool(recurring, field="recurring")
    cleaned_note = _clean_note(note)
    cleaned_actor = _clean_actor(actor)
    created = now_ts()
    with transaction(conn):
        _present_pack(_pack_row(conn, cleaned_code), entry_count=0)
        for entry in _entries(conn, cleaned_code):
            stored = date.fromisoformat(entry["date"])
            if entry["name"].casefold() == cleaned_name.casefold() and _occurrences_collide(
                day, cleaned_recurring, stored, entry["recurring"]
            ):
                raise ConflictError(
                    f"pack {cleaned_code} already has {cleaned_name!r} "
                    f"occurring on {day.isoformat()}"
                )
        _insert_holiday_entry(
            conn,
            "holiday_pack_entries",
            "pack_code",
            scope=cleaned_code,
            day=day,
            name=cleaned_name,
            recurring=cleaned_recurring,
            note=cleaned_note,
            created=created,
            actor=cleaned_actor,
        )
        detail = {"date": day.isoformat(), "name": cleaned_name, "recurring": cleaned_recurring}
        _audit(conn, cleaned_actor, "entry_added", cleaned_code, detail)
        row = fetch_one(
            conn,
            f"{_ENTRY_SELECT} WHERE pack_code = ? AND holiday_date = ? AND name = ? COLLATE NOCASE",
            (cleaned_code, day.isoformat(), cleaned_name),
        )
    if row is None:  # pragma: no cover - the insert above just wrote it
        raise DatabaseError(f"holiday pack entry for {cleaned_code} vanished after insert")
    return _present_entry(row)


def list_entries(
    conn: sqlite3.Connection, code: str, *, limit: int = 500, offset: int = 0
) -> list[dict[str, Any]]:
    """A pack's entries in date order."""
    require_holidaypack_schema(conn)
    require_pagination(limit, offset)
    cleaned_code = require_code(code, field="pack code")
    _present_pack(_pack_row(conn, cleaned_code), entry_count=0)
    entries = _entries(conn, cleaned_code)
    return entries[offset : offset + limit]


def remove_entry(
    conn: sqlite3.Connection,
    code: str,
    holiday_date: str,
    name: str,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Remove one entry from a pack; applied holidays are unaffected."""
    require_holidaypack_schema(conn)
    cleaned_code = require_code(code, field="pack code")
    day = require_date(holiday_date, field="holiday date")
    cleaned_name = _clean_holiday_name(name)
    cleaned_actor = _clean_actor(actor)
    with transaction(conn):
        _present_pack(_pack_row(conn, cleaned_code), entry_count=0)
        shown = next(
            (
                entry
                for entry in _entries(conn, cleaned_code)
                if entry["date"] == day.isoformat()
                and entry["name"].casefold() == cleaned_name.casefold()
            ),
            None,
        )
        if shown is None:
            raise NotFoundError(
                "holiday pack entry", f"{cleaned_code}/{day.isoformat()}/{cleaned_name}"
            )
        conn.execute("DELETE FROM holiday_pack_entries WHERE id = ?", (int(shown["id"]),))
        detail = {"date": day.isoformat(), "name": shown["name"]}
        _audit(conn, cleaned_actor, "entry_removed", cleaned_code, detail)
    return {**shown, "deleted": True}


def _apply_outcome(conn: sqlite3.Connection, entry: dict[str, Any], site_code: str) -> str:
    """How one entry meets the calendar: create, skip, or conflict."""
    rows = fetch_all(conn, "SELECT * FROM holidays WHERE site_code = ?", (site_code,))
    day = date.fromisoformat(entry["date"])
    outcome = "created"
    for row in rows:
        if str(row["name"]).casefold() != entry["name"].casefold():
            continue
        # Judge every same-name stored holiday before deciding: a
        # corrupt row must fail closed, and a clash anywhere wins
        # over an identical row regardless of row order.
        presented = _present_holiday(row)
        stored = date.fromisoformat(presented["stored_date"])
        if stored == day:
            identical = (
                presented["recurring"] == entry["recurring"] and presented["note"] == entry["note"]
            )
            if not identical:
                return "conflict"
            outcome = "skipped"
        elif _occurrences_collide(day, entry["recurring"], stored, presented["recurring"]):
            return "conflict"
    return outcome


def apply_pack(
    conn: sqlite3.Connection,
    code: str,
    *,
    site_code: str | None = None,
    dry_run: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Copy a pack's entries into the holiday calendar.

    No site means the global calendar. Entries already present
    identically are skipped; an entry clashing with a different
    stored holiday (same date and name, or a recurring occurrence
    collision) is reported under ``conflicts`` and never overwrites
    it. ``dry_run`` reports the same outcome without writing.
    Re-applying a pack is therefore safe: everything skips.
    """
    require_holidaypack_schema(conn)
    require_holidays_schema(conn)
    cleaned_code = require_code(code, field="pack code")
    cleaned_site = _clean_site(conn, site_code)
    cleaned_dry_run = _clean_bool(dry_run, field="dry_run")
    cleaned_actor = _clean_actor(actor)
    with transaction(conn):
        pack = _shown_pack(conn, _pack_row(conn, cleaned_code))
        if not pack["entries"]:
            raise ValidationError(f"holiday pack {cleaned_code} has no entries to apply")
        outcomes: dict[str, list[dict[str, Any]]] = {"created": [], "skipped": [], "conflicts": []}
        for entry in pack["entries"]:
            outcome = _apply_outcome(conn, entry, cleaned_site)
            summary = {field: entry[field] for field in ("date", "name", "recurring")}
            if outcome == "created" and not cleaned_dry_run:
                holidays.create_holiday(
                    conn,
                    entry["date"],
                    entry["name"],
                    site_code=cleaned_site or None,
                    recurring=entry["recurring"],
                    note=entry["note"],
                    actor=cleaned_actor,
                )
            outcomes["conflicts" if outcome == "conflict" else outcome].append(summary)
        counts = {
            f"{key[:-1] if key == 'conflicts' else key}_count": len(v)
            for key, v in outcomes.items()
        }
        result = {
            "code": cleaned_code,
            "site_code": cleaned_site or None,
            "dry_run": cleaned_dry_run,
            **outcomes,
            **counts,
        }
        if not cleaned_dry_run:
            detail = {"site_code": cleaned_site or None, **{k: len(v) for k, v in outcomes.items()}}
            _audit(conn, cleaned_actor, "applied", cleaned_code, detail)
    return result
