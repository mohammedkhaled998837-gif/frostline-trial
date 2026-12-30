"""Dock door blackout handlers for snapshot import (version 27).

A blackout is named by its door code, window, and the moment it
was recorded: cancelling frees the slot, so the same window can
be recorded again later and both rows are history a restore must
keep. Row shapes are judged canonical, exactly as the service
stores them -- an upper-case door code, whole-second UTC window
stamps at most 366 days apart, a spacing-collapsed reason, and
cancellation stamps that agree with the status -- so a restored
blackout blocks (or does not block) its door exactly as the
source one did. A cancelled blackout is terminal: an identical
re-import converges, but import never rewrites or resurrects
one, while an active row the source has since cancelled is
cancelled here under ``update``. An incoming active window must
not overlap another active blackout on the door, the rule the
service applies at creation. When the door register is present
the door must be real (a retired door still restores its
history); without the register the code alone is recorded, as
at creation.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.blackout_common import FIELDS, STATUSES, _clean_reason, _clean_window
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


def _blackout_row(row: dict[str, Any]) -> tuple[Any, ...]:
    door = _canonical(row, "door_code", require_code(_text(row, "door_code"), field="door code"))
    start, end = _clean_window(_text(row, "starts_at"), _text(row, "ends_at"))
    _canonical(row, "starts_at", start)
    _canonical(row, "ends_at", end)
    reason = _canonical(row, "reason", _clean_reason(_text(row, "reason")))
    status = require_choice(_text(row, "status"), STATUSES, field="blackout status")
    created = _canonical(row, "created_at", _required_timestamp(row, "created_at"))
    updated = _canonical(row, "updated_at", _required_timestamp(row, "updated_at"))
    label = f"dock door blackout {door}/{start}/{end}"
    if updated < created:
        raise ValidationError(f"{label} was updated before it was created")
    cancelled = _canonical(row, "cancelled_at", _opt_timestamp(row, "cancelled_at"))
    if (status == "cancelled") != bool(cancelled):
        raise ValidationError(f"{label} is {status} but its cancelled_at disagrees")
    if cancelled and cancelled < created:
        raise ValidationError(f"{label} was cancelled before it was created")
    cancelled_by = _text(row, "cancelled_by")
    if status == "cancelled":
        cancelled_by = _canonical_actor(row, "cancelled_by", clean_actor)
    elif cancelled_by:
        raise ValidationError(f"{label} is active but carries a cancelled_by")
    return (
        door,
        start,
        end,
        reason,
        status,
        created,
        _canonical_actor(row, "created_by", clean_actor),
        updated,
        _canonical_actor(row, "updated_by", clean_actor),
        cancelled,
        cancelled_by,
    )


def import_dock_door_blackouts(imp: _Importer, rows: list[Any]) -> None:
    consumed: dict[tuple[Any, ...], int] = {}

    def handle(row: dict[str, Any]) -> None:
        values = _blackout_row(row)
        _require_register_door(imp, str(values[0]), noun="dock door blackout", restore="blackouts")
        candidates = imp.conn.execute(
            "SELECT * FROM dock_door_blackouts WHERE door_code = ? "
            "AND starts_at = ? AND ends_at = ? AND created_at = ? ORDER BY id",
            (values[0], values[1], values[2], values[5]),
        ).fetchall()
        identical = [
            stored for stored in candidates if values == tuple(stored[field] for field in FIELDS)
        ]
        existing = _consumed_existing(consumed, values, identical)
        if existing is None and not identical:
            # The same recording, since changed: an active row the
            # source cancelled (or reworded) is the one meant. A
            # cancelled row beside an incoming active one with a
            # different recording moment never reaches here, so
            # re-recorded windows restore as new history.
            existing = next(
                (stored for stored in candidates if stored["status"] == values[4]),
                # Only a cancellation claims the active row it ends;
                # an active row beside a cancelled twin is the
                # re-recorded replacement, even within one second.
                candidates[0] if candidates and values[4] == "cancelled" else None,
            )
        existing_id = int(existing["id"]) if existing is not None else None
        _refuse_door_window_overlap(
            imp,
            "dock_door_blackouts",
            "active",
            values[4],
            "reason",
            "is already blacked out",
            values,
            existing_id,
        )
        label = f"dock door blackout {values[0]}/{values[1]}/{values[2]}"
        _terminal_field_upsert(
            imp,
            "dock_door_blackouts",
            f"{values[0]}/{values[1]}/{values[2]}/{values[5]}",
            existing,
            label=label,
            terminal_statuses=("cancelled",),
            table="dock_door_blackouts",
            fields=FIELDS,
            values=values,
            insert_values=values,
        )

    # Cancelled rows land first: a window the source cancelled
    # frees its slot before a replacement active window that
    # overlaps it is judged.
    ordered = sorted(
        rows,
        key=lambda row: 0 if isinstance(row, dict) and row.get("status") == "cancelled" else 1,
    )
    imp._each("dock_door_blackouts", ordered, handle)
