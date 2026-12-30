"""Chamber defrost schedule handlers for snapshot import (version 28).

A schedule is named by its chamber code, weekday (0 is Monday),
and UTC start clock, the table's own unique key. Row shapes are
judged canonical, exactly as the service stores them -- an
upper-case chamber code, a whole-number weekday, a canonical
``HH:MM`` start (``24:00`` is a close, never a defrost start), a
duration of 1-720 minutes, a trimmed note, and a 0/1 enabled
flag -- so a restored run fires exactly when the source one did.
Nothing here is terminal: deleting a schedule is outright and
disabling only parks it, so rows reconcile normally under every
conflict policy. An incoming enabled run must not overlap
another enabled run on the chamber anywhere in the weekly
cycle, Sunday spill into Monday included, the rule the service
applies at creation; disabled rows land first so a run the
source parked frees its slot before its replacement is judged.
When the chamber register is present the chamber must be real
(a decommissioned chamber still restores its recorded pattern);
without the register the code alone is recorded, as at creation.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.defrost import MAX_DURATION_MINUTES, MAX_NOTE
from frostline.errors import ValidationError
from frostline.holidaypack_common import clean_actor
from frostline.interchange_import_common import (
    _canonical,
    _canonical_stamps,
    _flag,
    _int,
    _require_register_chamber,
    _text,
)
from frostline.sitehours_common import WEEKDAYS, parse_time
from frostline.validation import optional_text, refuse_hostile_text, require_code

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


# The service's own cleaners are private to frostline.defrost and
# not exported, so the same judgements are spelled here from its
# public bounds; keep them in step if the bounds ever move.
def _clean_duration(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_DURATION_MINUTES:
        raise ValidationError(f"defrost duration must be 1-720 minutes, got {value!r}")
    return value


def _clean_note(value: str) -> str:
    cleaned = optional_text(value, field="defrost note", max_length=MAX_NOTE)
    refuse_hostile_text(cleaned, field="defrost note")
    return cleaned


def _start_minutes(schedule: dict[str, Any]) -> int:
    hour, minute = schedule["starts_at"].split(":")
    return int(schedule["weekday"]) * 1440 + int(hour) * 60 + int(minute)


def _overlaps(first: dict[str, Any], second: dict[str, Any]) -> bool:
    """Weekly-cycle overlap, spill past Sunday included."""
    start, end = _start_minutes(first), _start_minutes(first) + first["duration_minutes"]
    other = _start_minutes(second)
    other_end = other + second["duration_minutes"]
    week = 7 * 24 * 60
    return any(other + shift < end and other_end + shift > start for shift in (-week, 0, week))


def _defrost_row(row: dict[str, Any]) -> tuple[Any, ...]:
    chamber = _canonical(
        row, "chamber_code", require_code(_text(row, "chamber_code"), field="chamber code")
    )
    if "weekday" not in row:
        raise ValidationError("weekday is required, got no weekday")
    weekday = _int(row, "weekday")
    if not 0 <= weekday <= 6:
        raise ValidationError(f"weekday must be between 0 and 6, got {weekday}")
    starts = _canonical(
        row, "starts_at", parse_time(_text(row, "starts_at"), field="defrost start")
    )
    if "duration_minutes" not in row:
        raise ValidationError("duration_minutes is required, got no duration")
    duration = _clean_duration(_int(row, "duration_minutes"))
    note = _canonical(row, "note", _clean_note(_text(row, "note")))
    enabled = _flag(row, "enabled", default=1)
    label = f"chamber defrost schedule {chamber}/{WEEKDAYS[weekday]}/{starts}"
    return (
        chamber,
        weekday,
        starts,
        duration,
        note,
        enabled,
        *_canonical_stamps(row, label, clean_actor),
    )


def _refuse_overlap(imp: _Importer, values: tuple[Any, ...], exclude_id: int | None) -> None:
    """An enabled run must not overlap another enabled run on the chamber."""
    if not values[5]:
        return
    candidate = {"weekday": values[1], "starts_at": values[2], "duration_minutes": values[3]}
    rows = imp.conn.execute(
        "SELECT id, weekday, starts_at, duration_minutes FROM chamber_defrost_schedules "
        "WHERE chamber_code = ? AND enabled = 1 ORDER BY weekday, starts_at, id",
        (values[0],),
    ).fetchall()
    for stored in rows:
        if exclude_id is not None and int(stored["id"]) == exclude_id:
            continue
        other = {
            "weekday": stored["weekday"],
            "starts_at": stored["starts_at"],
            "duration_minutes": stored["duration_minutes"],
        }
        coherent = type(other["weekday"]) is int and 0 <= other["weekday"] <= 6
        if coherent:
            try:
                coherent = (
                    parse_time(other["starts_at"], field="defrost start") == other["starts_at"]
                    and _clean_duration(other["duration_minutes"]) == other["duration_minutes"]
                )
            except ValidationError:
                coherent = False
        if not coherent:
            raise ValidationError(
                f"chamber {values[0]} has an incoherent stored defrost schedule "
                f"(id {stored['id']}); repair it before importing"
            )
        if _overlaps(candidate, other):
            raise ValidationError(
                f"defrost run on {WEEKDAYS[values[1]]} at {values[2]} for "
                f"{values[3]} minutes overlaps schedule {stored['id']} on "
                f"{WEEKDAYS[stored['weekday']]} at {stored['starts_at']} for "
                f"{stored['duration_minutes']} minutes on chamber {values[0]}"
            )


def import_chamber_defrost_schedules(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _defrost_row(row)
        _require_register_chamber(
            imp, str(values[0]), noun="chamber defrost schedule", restore="defrost schedules"
        )
        existing = imp.conn.execute(
            "SELECT id FROM chamber_defrost_schedules WHERE chamber_code = ? "
            "AND weekday = ? AND starts_at = ?",
            (values[0], values[1], values[2]),
        ).fetchone()
        existing_id = int(existing["id"]) if existing is not None else None
        _refuse_overlap(imp, values, existing_id)
        imp.upsert(
            "chamber_defrost_schedules",
            f"{values[0]}/{values[1]}/{values[2]}",
            existing_id,
            insert_sql=(
                "INSERT INTO chamber_defrost_schedules (chamber_code, weekday, "
                "starts_at, duration_minutes, note, enabled, created_at, "
                "created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE chamber_defrost_schedules SET chamber_code = ?, "
                "weekday = ?, starts_at = ?, duration_minutes = ?, note = ?, "
                "enabled = ?, created_at = ?, created_by = ?, updated_at = ?, "
                "updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing_id),
        )

    # Disabled rows land first: a run the source parked frees its
    # slot before an enabled replacement overlapping it is judged.
    ordered = sorted(
        rows,
        key=lambda row: 0 if isinstance(row, dict) and row.get("enabled") in (0, False) else 1,
    )
    imp._each("chamber_defrost_schedules", ordered, handle)
