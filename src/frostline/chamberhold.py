"""Chamber access holds: which chambers are fenced off, and why.

An access hold is the register entry behind a simple operator
question -- may anyone enter this chamber, or move stock into
or out of it, today? Placing a hold records the category
(safety, maintenance, contamination, security, calibration,
other), how severe the finding is (minor, major, critical), why
the chamber was fenced off, an optional note, and an optional
review date. At most one hold per chamber is ``active``; placing
a second is a conflict naming the hold already in force.
Releasing keeps the row for history, with who released it and
why, and frees the chamber for a later hold. A released hold
cannot change.

The chamber is keyed by code text. When the chamber register
exists the chamber must be real (duplicate twins, a
non-canonical register code, and unknown statuses fail closed);
a decommissioned chamber takes no new hold, while rewording or
releasing an existing one stays open as history-keeping. A
chamber already in ``maintenance`` status may still be held --
that is exactly when the fence matters. Releasing an orphan
hold -- one whose chamber the register does not hold -- also
stays open, as the repair path. Movement services enforce the
register through :func:`refuse_if_access_held`; a database from
before the chamber-hold migration has no table and moves stock
as before, while corrupt stored holds fail closed rather than
vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical chamber code, category, severity, reason,
note, review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two
active holds for one chamber are likewise incoherent, because
placing refuses that shape and only a hand-restored row can
make it.
"""

from __future__ import annotations

import sqlite3

from frostline import audit, holds_service
from frostline.chamberhold_common import _CLEANERS, CATEGORIES, FIELDS
from frostline.chamberhold_schema import chamberhold_present, require_chamberhold_schema
from frostline.holds_common import MAX_NOTE, MAX_REASON, SEVERITIES, STATUSES

Connection = sqlite3.Connection

CHAMBER_STATUSES: tuple[str, ...] = ("active", "maintenance", "decommissioned")

__all__ = [
    "CATEGORIES",
    "FIELDS",
    "MAX_NOTE",
    "MAX_REASON",
    "SEVERITIES",
    "STATUSES",
    "check_chamber_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_access_held",
    "release_hold",
    "update_hold",
]

_SPEC = holds_service.hold_register(
    table="chamber_access_holds",
    code_field="chamber_code",
    code_label="chamber code",
    label="chamber access hold",
    key_noun="chamber",
    register_noun="chamber",
    hold_kind="access",
    refuse_tail="entry and stock movement must not proceed",
    status_label="chamber hold status",
    register_table="chambers",
    register_statuses=CHAMBER_STATUSES,
    blocked_status="decommissioned",
    judge_all_rows=True,
    require_schema=require_chamberhold_schema,
    schema_present=chamberhold_present,
    cleaners=_CLEANERS,
    audit=audit.entity_recorder("chamber_access_hold", "chamber_hold"),
)


# Get, update, and release name no register code, so they bind
# from the shared operations; place, list, and check bind from
# the shared code operations, which rebuild the signature
# around chamber_code and the safety category default.
get_hold, update_hold, release_hold, place_hold, list_holds, check_chamber_hold = (
    holds_service.bind_hold_operations(
        _SPEC,
        code_param="chamber_code",
        check_name="check_chamber_hold",
        default_category="safety",
    )
)


def refuse_if_access_held(conn: Connection, chamber_code: str) -> None:
    """Refuse entry and stock movement for a chamber under a hold.

    For movement services to call inside their transaction. A
    database from before the chamber-hold migration has no table
    and moves stock as before; when the table exists its rows
    are judged fail-closed, so a corrupt stored hold blocks
    rather than vanishing. The chamber code is judged and
    canonicalised here, so a lookalike spelling cannot slip past
    the register.
    """
    holds_service.refuse_if_held(_SPEC, conn, chamber_code)
