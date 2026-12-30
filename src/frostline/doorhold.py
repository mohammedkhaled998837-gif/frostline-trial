"""Dock door access holds: which doors are fenced off, and why.

An access hold is the register entry behind a simple operator
question -- may a truck book or use this door today? Placing a
hold records the category (safety, maintenance, damage,
security, contamination, other), how severe the finding is
(minor, major, critical), why the door was fenced off, an
optional note, and an optional review date. At most one hold
per door is ``active``; placing a second is a conflict naming
the hold already in force. Releasing keeps the row for history,
with who released it and why, and frees the door for a later
hold. A released hold cannot change.

The door is keyed by code text. When the door register exists
the door must be real (duplicate twins, a non-canonical
register code, and unknown statuses fail closed); a retired
door takes no new hold, while rewording or releasing an
existing one stays open as history-keeping. A door already in
``maintenance`` status may still be held -- that is exactly
when the fence matters. Releasing an orphan hold -- one whose
door the register does not hold -- also stays open, as the
repair path. Booking services enforce the register through
:func:`refuse_if_door_held`; a database from before the
door-hold migration has no table and books doors as before,
while corrupt stored holds fail closed rather than vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical door code, category, severity, reason,
note, review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two
active holds for one door are likewise incoherent, because
placing refuses that shape and only a hand-restored row can
make it. The vocabulary, cleaners, field order, presentation,
and register specification live in
:mod:`frostline.doorhold_register` and are re-exported here, so
the snapshot importer can spell the same judgements once; the
public operations remain below.
"""

from __future__ import annotations

import sqlite3

from frostline import holds_service
from frostline.holds_common import MAX_ID, MAX_NOTE, MAX_REASON, STATUSES

Connection = sqlite3.Connection

__all__ = [
    "CATEGORIES",
    "FIELDS",
    "MAX_ID",
    "MAX_NOTE",
    "MAX_REASON",
    "SEVERITIES",
    "STATUSES",
    "check_door_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_door_held",
    "release_hold",
    "update_hold",
]


def refuse_if_door_held(conn: Connection, door_code: str) -> None:
    """Refuse bookings and truck movements for a door under a hold.

    For booking services to call inside their transaction. A
    database from before the door-hold migration has no table
    and books doors as before; when the table exists its rows
    are judged fail-closed, so a corrupt stored hold blocks
    rather than vanishing. The door code is judged and
    canonicalised here, so a lookalike spelling cannot slip
    past the register.
    """
    holds_service.refuse_if_held(_SPEC, conn, door_code)


# The register definition (doorhold_register) is re-exported here so
# callers, including the snapshot importer, see one door-hold module;
# the operations above read _SPEC at call time.
from frostline.doorhold_register import (  # noqa: E402, F401
    _CLEANERS,
    _SPEC,
    CATEGORIES,
    DOOR_STATUSES,
    FIELDS,
    SEVERITIES,
)

# Get, update, and release name no register code, so they bind
# from the shared operations; place, list, and check bind from
# the shared code operations, which rebuild the signature
# around door_code and the safety category default.
get_hold, update_hold, release_hold, place_hold, list_holds, check_door_hold = (
    holds_service.bind_hold_operations(
        _SPEC, code_param="door_code", check_name="check_door_hold", default_category="safety"
    )
)
