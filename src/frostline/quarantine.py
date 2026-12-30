"""Location quarantine zones: which locations are fenced off, and why.

A quarantine hold is the register entry behind a simple operator
question -- may stock move into or out of this location today?
Placing a hold records the kind of zone (quality, pest,
temperature, damage, other), why it was fenced off, an optional
note, and an optional review date. At most one hold per location
is ``active``; placing a second is a conflict naming the hold
already in force. Releasing keeps the row for history, with who
released it and why, and frees the location for a later hold. A
released hold cannot change.

The location is keyed by code text. When the location register
exists the location must be real (duplicate twins, a
non-canonical register code, and unknown statuses fail closed);
a decommissioned location takes no new hold, while rewording or
releasing an existing one stays open as history-keeping.
Releasing an orphan hold -- one whose location the register
does not hold -- also stays open, as the repair path. Movement
services enforce the register through
:func:`refuse_if_quarantined`; a database from before the
quarantine migration has no table and moves stock as before,
while corrupt stored holds fail closed rather than vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical location code, zone kind, reason, note,
review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two active
holds for one location are likewise incoherent, because placing
refuses that shape and only a hand-restored row can make it.

The mechanics live in the shared hold-register head; this
module spells only the zone-kind field the category/severity
registers do not carry.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, holds_operations
from frostline.errors import StateError
from frostline.holds_common import MAX_NOTE, MAX_REASON, STATUSES
from frostline.holidaypack_common import clean_actor
from frostline.quarantine_common import (
    FIELDS,
    ZONE_KINDS,
    _clean_id,
    _clean_kind,
    _clean_note,
    _clean_reason,
    _clean_review_by,
    _present,
)
from frostline.quarantine_schema import quarantine_present, require_quarantine_schema
from frostline.validation import require_choice, require_code, require_pagination

Connection = sqlite3.Connection
_audit = audit.entity_recorder("location_quarantine_hold", "quarantine")

__all__ = [
    "FIELDS",
    "MAX_NOTE",
    "MAX_REASON",
    "STATUSES",
    "ZONE_KINDS",
    "check_quarantine",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_quarantined",
    "release_hold",
    "update_hold",
]

_SPEC = holds_operations.HoldRegisterHead(
    table="location_quarantine_holds",
    code_field="location_code",
    label="location quarantine hold",
    key_noun="location",
    register_noun="location",
    hold_kind="quarantine",
    register_table="locations",
    register_statuses=("active", "blocked", "decommissioned"),
    blocked_status="decommissioned",
    judge_all_rows=True,
    require_schema=require_quarantine_schema,
    schema_present=quarantine_present,
    present=_present,
    clean_note=_clean_note,
    clean_id=_clean_id,
    audit=_audit,
)


def refuse_if_quarantined(conn: Connection, location_code: str) -> None:
    """Refuse stock movement for a location under quarantine.

    For movement services to call inside their transaction. A
    database from before the quarantine migration has no table
    and moves stock as before; when the table exists its rows are
    judged fail-closed, so a corrupt stored hold blocks rather
    than vanishing. The location code is judged and canonicalised
    here, so a lookalike spelling cannot slip past the register.
    """
    cleaned = require_code(location_code, field="location code")
    if not quarantine_present(conn):
        return
    active = holds_operations.active_hold(_SPEC, conn, cleaned)
    if active is not None:
        raise StateError(
            f"location {cleaned} is under {active['zone_kind']} quarantine since "
            f"{active['created_at']} ({active['reason']}); stock must not move there"
        )


def place_hold(
    conn: Connection,
    location_code: str,
    reason: str,
    *,
    zone_kind: str = "quality",
    note: str | None = None,
    review_by: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Place a quarantine hold on one location (see module docstring)."""
    require_quarantine_schema(conn)
    cleaned_location = require_code(location_code, field="location code")
    cleaned = {
        "zone_kind": _clean_kind(zone_kind),
        "reason": _clean_reason(reason),
        "note": _clean_note(note),
        "review_by": _clean_review_by(review_by),
    }
    cleaned_actor = clean_actor(actor)
    return holds_operations.place_head(_SPEC, conn, cleaned_location, cleaned, cleaned_actor)


def get_hold(conn: Connection, hold_id: int) -> dict[str, Any]:
    """One quarantine hold by id, whatever its status."""
    return holds_operations.get_hold(_SPEC, conn, hold_id)


def list_holds(
    conn: Connection,
    *,
    location_code: str | None = None,
    status: str | None = None,
    zone_kind: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Holds newest first, filtered; filters judged before stored rows."""
    require_quarantine_schema(conn)
    require_pagination(limit, offset)
    cleaned_location = (
        require_code(location_code, field="location code") if location_code is not None else None
    )
    cleaned_status = (
        require_choice(status, STATUSES, field="quarantine hold status")
        if status is not None
        else None
    )
    cleaned_kind = _clean_kind(zone_kind) if zone_kind is not None else None
    shown = holds_operations.judged_holds(_SPEC, conn)
    kept = [
        hold
        for hold in shown
        if (cleaned_location is None or hold["location_code"] == cleaned_location)
        and (cleaned_status is None or hold["status"] == cleaned_status)
        and (cleaned_kind is None or hold["zone_kind"] == cleaned_kind)
    ]
    return kept[offset : offset + limit]


def update_hold(
    conn: Connection,
    hold_id: int,
    *,
    reason: str | None = None,
    note: str | None = None,
    zone_kind: str | None = None,
    review_by: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Reword an active hold; ``None`` keeps a field, empty clears note/review."""
    require_quarantine_schema(conn)
    cleaned_id = _clean_id(hold_id)
    cleaned_actor = clean_actor(actor)
    # The caller's fields are judged before any stored row, so a
    # bad reason, note, kind, or date is a validation error even
    # when the hold is missing, released, or corrupt.
    # Judged in signature order, so a call bad in two fields names
    # the earlier one; the mapping keeps column order for the write.
    cleaned_reason = _clean_reason(reason) if reason is not None else None
    cleaned_note = _clean_note(note) if note is not None else None
    cleaned_kind = _clean_kind(zone_kind) if zone_kind is not None else None
    cleaned_review = _clean_review_by(review_by) if review_by is not None else None
    cleaned = {
        "zone_kind": cleaned_kind,
        "reason": cleaned_reason,
        "note": cleaned_note,
        "review_by": cleaned_review,
    }
    fields = ("zone_kind", "reason", "note", "review_by")
    return holds_operations.update_fields(
        _SPEC, conn, cleaned_id, cleaned_actor=cleaned_actor, cleaned=cleaned, fields=fields
    )


def release_hold(
    conn: Connection,
    hold_id: int,
    *,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Release an active hold, keeping its history.

    Re-releasing is a no-op. Releasing an orphan hold -- one whose
    location the register does not hold -- stays open as the
    repair path, so only the hold being released is judged here.
    """
    return holds_operations.release_hold(_SPEC, conn, hold_id, note=note, actor=actor)


def check_quarantine(conn: Connection, location_code: str) -> dict[str, Any]:
    """Is the location under quarantine right now, and under which hold?"""
    require_quarantine_schema(conn)
    cleaned = require_code(location_code, field="location code")
    holds_operations.require_register(_SPEC, conn, cleaned, for_write=False)
    active = holds_operations.active_hold(_SPEC, conn, cleaned)
    return {"location_code": cleaned, "quarantined": active is not None, "hold": active}
