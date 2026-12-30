"""Dock door maintenance window handlers for snapshot import (version 31).

A window is named by its door code, window, and the moment it
was recorded: completing or cancelling frees the slot, so the
same window can be planned again later and both rows are
history a restore must keep. Row shapes are judged canonical,
exactly as the service stores them -- an upper-case door code,
whole-second UTC window stamps at most 92 days apart, a
spacing-collapsed work description, contractor, and work-order
code, and closing stamps that agree with the status and with
the last update -- so a restored window blocks (or does not
block) its door exactly as the source one did. A completed or
cancelled window is terminal: an identical re-import
converges, but import never rewrites or resurrects one, while
a scheduled row the source has since closed is closed here
under ``update``. An incoming scheduled window must not
overlap another scheduled window on the door, the rule the
service applies at scheduling. When the door register is
present the door must be real (a retired door still restores
its history); without the register the code alone is
recorded, as at scheduling.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.doormaint_common import (
    FIELDS,
    STATUSES,
    _clean_contractor,
    _clean_window,
    _clean_work,
    _clean_work_order,
)
from frostline.errors import ValidationError
from frostline.holidaypack_common import clean_actor
from frostline.interchange_import_common import (
    _canonical,
    _canonical_actor,
    _consumed_existing,
    _opt_timestamp,
    _refuse_door_window_overlap,
    _require_register_door,
    _required_timestamp,
    _terminal_field_upsert,
    _text,
)
from frostline.validation import require_choice, require_code

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_TERMINAL = ("completed", "cancelled")


def _window_row(row: dict[str, Any]) -> tuple[Any, ...]:
    door = _canonical(row, "door_code", require_code(_text(row, "door_code"), field="door code"))
    start, end = _clean_window(_text(row, "starts_at"), _text(row, "ends_at"))
    _canonical(row, "starts_at", start)
    _canonical(row, "ends_at", end)
    work = _canonical(row, "work", _clean_work(_text(row, "work")))
    contractor = _canonical(row, "contractor", _clean_contractor(_text(row, "contractor")))
    work_order = _canonical(row, "work_order", _clean_work_order(_text(row, "work_order")))
    status = require_choice(_text(row, "status"), STATUSES, field="maintenance status")
    created = _canonical(row, "created_at", _required_timestamp(row, "created_at"))
    updated = _canonical(row, "updated_at", _required_timestamp(row, "updated_at"))
    label = f"dock door maintenance window {door}/{start}/{end}"
    if updated < created:
        raise ValidationError(f"{label} was updated before it was created")
    closed = _canonical(row, "closed_at", _opt_timestamp(row, "closed_at"))
    if (status in _TERMINAL) != bool(closed):
        raise ValidationError(f"{label} is {status} but its closed_at disagrees")
    closed_by = _text(row, "closed_by")
    if status in _TERMINAL:
        if closed < created:
            raise ValidationError(f"{label} was closed before it was created")
        closed_by = _canonical_actor(row, "closed_by", clean_actor)
        # Closing stamps the closure and the update in one write,
        # and a closed window cannot change afterwards.
        if closed != updated or closed_by != _text(row, "updated_by"):
            raise ValidationError(f"{label} closing stamps disagree with the last update")
    elif closed_by:
        raise ValidationError(f"{label} is scheduled but carries a closed_by")
    return (
        door,
        start,
        end,
        work,
        contractor,
        work_order,
        status,
        created,
        _canonical_actor(row, "created_by", clean_actor),
        updated,
        _canonical_actor(row, "updated_by", clean_actor),
        closed,
        closed_by,
    )


def import_dock_door_maintenance_windows(imp: _Importer, rows: list[Any]) -> None:
    consumed: dict[tuple[Any, ...], int] = {}
    # Identities the document itself closes: a scheduled row beside
    # its own closed twin is the re-planned replacement, while a
    # scheduled row claiming a closed identity the document does
    # not carry is an older document trying to resurrect it.
    closed_keys = {
        (row.get("door_code"), row.get("starts_at"), row.get("ends_at"), row.get("created_at"))
        for row in rows
        if isinstance(row, dict) and row.get("status") in _TERMINAL
    }

    def handle(row: dict[str, Any]) -> None:
        values = _window_row(row)
        _require_register_door(
            imp, str(values[0]), noun="dock door maintenance window", restore="maintenance"
        )
        candidates = imp.conn.execute(
            "SELECT * FROM dock_door_maintenance_windows WHERE door_code = ? "
            "AND starts_at = ? AND ends_at = ? AND created_at = ? ORDER BY id",
            (values[0], values[1], values[2], values[7]),
        ).fetchall()
        identical = [
            stored for stored in candidates if values == tuple(stored[field] for field in FIELDS)
        ]
        existing = _consumed_existing(consumed, values, identical)
        if existing is None and not identical:
            # The same recording, since changed: a scheduled row
            # the source reworded or closed is the one meant. A
            # closed row beside an incoming scheduled one is the
            # re-planned replacement, even within one second, so
            # only a closing claims the scheduled row it ends --
            # or the other ending, which the terminal guard then
            # refuses to rewrite.
            existing = next(
                (stored for stored in candidates if stored["status"] == values[6]),
                next(
                    (stored for stored in candidates if stored["status"] == "scheduled"),
                    candidates[0] if candidates else None,
                )
                if values[6] in _TERMINAL
                or (values[0], values[1], values[2], values[7]) not in closed_keys
                else None,
            )
        existing_id = int(existing["id"]) if existing is not None else None
        _refuse_door_window_overlap(
            imp,
            "dock_door_maintenance_windows",
            "scheduled",
            values[6],
            "work",
            "already has maintenance",
            values,
            existing_id,
        )
        label = f"dock door maintenance window {values[0]}/{values[1]}/{values[2]}"
        _terminal_field_upsert(
            imp,
            "dock_door_maintenance_windows",
            f"{values[0]}/{values[1]}/{values[2]}/{values[7]}",
            existing,
            label=label,
            terminal_statuses=_TERMINAL,
            table="dock_door_maintenance_windows",
            fields=FIELDS,
            values=values,
            insert_values=values,
        )

    # Closed rows land first: a window the source completed or
    # cancelled frees its slot before a replacement scheduled
    # window that overlaps it is judged.
    ordered = sorted(
        rows,
        key=lambda row: 0 if isinstance(row, dict) and row.get("status") in _TERMINAL else 1,
    )
    imp._each("dock_door_maintenance_windows", ordered, handle)
