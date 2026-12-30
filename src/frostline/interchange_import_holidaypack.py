"""Holiday-pack handlers for snapshot import (version 26).

A pack is named by its code and an entry by that code plus its
stored date and name, the tables' own unique keys, and both
reconcile normally: republishing a pack replaces its wording,
removing an entry deletes it, and nothing about a row is
terminal. Row shapes are judged canonical, exactly as the
service stores them -- an upper-case pack code, spacing-collapsed
names, trimmed description, source, and note -- so a restored
pack applies to the calendar exactly as the source pack did.
An entry needs its pack, restored from the packs section or
already present, and its occurrences must not collide with a
same-named entry already in the pack, the same rule the service
applies when an entry is added. Restoring a pack changes no
calendar; applied holidays are restored with the holidays
section, not from here.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.holidaypack_common import (
    _clean_description,
    _clean_pack_name,
    _clean_source,
    clean_actor,
)
from frostline.holidays import _occurrences_collide
from frostline.holidays_common import _clean_name as _clean_holiday_name
from frostline.holidays_common import _clean_note
from frostline.interchange_import_common import _canonical, _canonical_stamps, _flag, _text
from frostline.validation import require_code, require_date

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _pack_row(row: dict[str, Any]) -> tuple[Any, ...]:
    code = _canonical(row, "code", require_code(_text(row, "code"), field="pack code"))
    name = _canonical(row, "name", _clean_pack_name(_text(row, "name")))
    description = _canonical(row, "description", _clean_description(_text(row, "description")))
    source = _canonical(row, "source", _clean_source(_text(row, "source")))
    stamps = _canonical_stamps(row, f"holiday pack {code}", clean_actor)
    return (code, name, description, source, *stamps)


def import_holiday_packs(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _pack_row(row)
        existing = imp.conn.execute(
            "SELECT id FROM holiday_packs WHERE code = ?", (values[0],)
        ).fetchone()
        existing_id = int(existing["id"]) if existing is not None else None
        imp.upsert(
            "holiday_packs",
            str(values[0]),
            existing_id,
            insert_sql=(
                "INSERT INTO holiday_packs (code, name, description, source, "
                "created_at, created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE holiday_packs SET code = ?, name = ?, description = ?, "
                "source = ?, created_at = ?, created_by = ?, updated_at = ?, "
                "updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing_id),
        )

    imp._each("holiday_packs", rows, handle)


def _entry_row(imp: _Importer, row: dict[str, Any]) -> tuple[Any, ...]:
    pack_code = _canonical(
        row, "pack_code", require_code(_text(row, "pack_code"), field="pack code")
    )
    day = require_date(_text(row, "holiday_date"), field="holiday date")
    _canonical(row, "holiday_date", day.isoformat())
    name = _canonical(row, "name", _clean_holiday_name(_text(row, "name")))
    recurring = _flag(row, "recurring", default=0)
    note = _canonical(row, "note", _clean_note(_text(row, "note")))
    pack = imp.conn.execute("SELECT id FROM holiday_packs WHERE code = ?", (pack_code,)).fetchone()
    if pack is None:
        raise ValidationError(
            f"holiday pack entry {pack_code}/{day.isoformat()}/{name} has no "
            "pack; restore the pack before its entries"
        )
    # A same-named entry whose occurrences collide (a one-off on a
    # recurring entry's occurrence, say) is refused by the service
    # when added, so a document carrying one is refused here too.
    # The entry's own stored row is not a collision with itself.
    stored_rows = imp.conn.execute(
        "SELECT holiday_date, recurring FROM holiday_pack_entries "
        "WHERE pack_code = ? AND name = ? COLLATE NOCASE",
        (pack_code, name),
    ).fetchall()
    for stored in stored_rows:
        if str(stored["holiday_date"]) == day.isoformat():
            continue
        stored_day = date.fromisoformat(str(stored["holiday_date"]))
        if _occurrences_collide(day, bool(recurring), stored_day, bool(stored["recurring"])):
            raise ValidationError(
                f"holiday pack {pack_code} already has {name!r} occurring on {day.isoformat()}"
            )
    label = f"holiday pack entry {pack_code}/{day.isoformat()}/{name}"
    stamps = _canonical_stamps(row, label, clean_actor)
    return (pack_code, day.isoformat(), name, recurring, note, *stamps)


def import_holiday_pack_entries(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _entry_row(imp, row)
        existing = imp.conn.execute(
            "SELECT id FROM holiday_pack_entries WHERE pack_code = ? "
            "AND holiday_date = ? AND name = ? COLLATE NOCASE",
            (values[0], values[1], values[2]),
        ).fetchone()
        existing_id = int(existing["id"]) if existing is not None else None
        imp.upsert(
            "holiday_pack_entries",
            f"{values[0]}/{values[1]}/{values[2]}",
            existing_id,
            insert_sql=(
                "INSERT INTO holiday_pack_entries (pack_code, holiday_date, "
                "name, recurring, note, created_at, created_by, updated_at, "
                "updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE holiday_pack_entries SET pack_code = ?, "
                "holiday_date = ?, name = ?, recurring = ?, note = ?, "
                "created_at = ?, created_by = ?, updated_at = ?, "
                "updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing_id),
        )

    imp._each("holiday_pack_entries", rows, handle)
