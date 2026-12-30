"""Location holds: which storage slots must not be used, and why.

A location hold is the register entry behind a simple operator
question -- may stock be put away into, picked from, or moved
through this slot today? Placing a hold records the category
(safety, maintenance, structural, security, contamination,
other), how severe the finding is (minor, major, critical), why
the slot was fenced off, an optional note, and an optional
review date. It is the access fence; the location quarantine
zone is the separate stock-isolation fence, and either can be
in force without the other. At most one hold per location is
``active``; placing a second is a conflict naming the hold
already in force. Releasing keeps the row for history, with who
released it and why, and frees the location for a later hold. A
released hold cannot change.

The location is keyed by code text. When the location register
exists the location must be real (duplicate twins, a
non-canonical register code, and unknown statuses fail closed);
a decommissioned location takes no new hold, while rewording or
releasing an existing one stays open as history-keeping. A
location already ``blocked`` may still be held -- that is
exactly when the fence matters. Releasing an orphan hold -- one
whose location the register does not hold -- also stays open,
as the repair path. Movement services enforce the register
through :func:`refuse_if_location_held`; a database from before
the location-hold migration has no table and uses locations as
before, while corrupt stored holds fail closed rather than
vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical location code, category, severity, reason,
note, review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two
active holds for one location are likewise incoherent, because
placing refuses that shape and only a hand-restored row can
make it.

The mechanics live in the shared hold-service core; this module
keeps the location wording, vocabularies, cleaners, and public
signatures, with the cleaners and field list importable for
the snapshot round.
"""

from __future__ import annotations

import sqlite3

from frostline import audit, holds_service
from frostline.holds_common import (
    MAX_ID,
    MAX_NOTE,
    MAX_REASON,
    SEVERITIES,
    STATUSES,
    hold_cleaners,
    hold_fields,
)
from frostline.locationhold_schema import locationhold_present, require_locationhold_schema
from frostline.locations import LOCATION_STATUSES

Connection = sqlite3.Connection

CATEGORIES: tuple[str, ...] = (
    "safety",
    "maintenance",
    "structural",
    "security",
    "contamination",
    "other",
)
FIELDS = hold_fields("location_code", "category", "severity", "reason", "note", "review_by")

__all__ = [
    "CATEGORIES",
    "FIELDS",
    "MAX_ID",
    "MAX_NOTE",
    "MAX_REASON",
    "SEVERITIES",
    "STATUSES",
    "check_location_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_location_held",
    "release_hold",
    "update_hold",
]

_CLEANERS = hold_cleaners(
    label="location hold",
    incoherent_label="location hold",
    categories=CATEGORIES,
    code_field="location_code",
    code_label="location code",
    fields=FIELDS,
)

_SPEC = holds_service.hold_register(
    table="location_holds",
    code_field="location_code",
    code_label="location code",
    label="location hold",
    key_noun="location",
    register_noun="location",
    hold_kind="access",
    refuse_tail="putaway, picking, and stock movement must not proceed",
    status_label="location hold status",
    register_table="locations",
    register_statuses=LOCATION_STATUSES,
    blocked_status="decommissioned",
    judge_all_rows=True,
    require_schema=require_locationhold_schema,
    schema_present=locationhold_present,
    cleaners=_CLEANERS,
    audit=audit.entity_recorder("location_hold", "location_hold"),
)


# Get, update, and release name no register code, so they bind
# from the shared operations; place, list, and check bind from
# the shared code operations, which rebuild the signature
# around location_code and the safety category default.
get_hold, update_hold, release_hold, place_hold, list_holds, check_location_hold = (
    holds_service.bind_hold_operations(
        _SPEC,
        code_param="location_code",
        check_name="check_location_hold",
        default_category="safety",
    )
)


def refuse_if_location_held(conn: Connection, location_code: str) -> None:
    """Refuse using a location under a hold.

    For putaway, picking, and stock-movement services to call
    inside their transaction. A database from before the
    location-hold migration has no table and uses locations as
    before; when the table exists its rows are judged
    fail-closed, so a corrupt stored hold blocks rather than
    vanishing. The location code is judged and canonicalised
    here, so a lookalike spelling cannot slip past the register.
    """
    holds_service.refuse_if_held(_SPEC, conn, location_code)
