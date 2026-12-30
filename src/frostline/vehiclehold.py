"""Vehicle holds: which yard vehicles must not roll, and why.

A vehicle hold is the register entry behind a simple operator
question -- may this trailer or container be dispatched, loaded,
or moved today? Placing a hold records the category (safety,
maintenance, damage, documentation, inspection, other), how
severe the finding is (minor, major, critical), why the vehicle
was fenced off, an optional note, and an optional review date.
It is the roadworthiness fence; retiring the vehicle is the
separate end-of-life state, and placing a hold never retires,
moves, or reassigns anything by itself. At most one hold per
vehicle is ``active``; placing a second is a conflict naming
the hold already in force. Releasing keeps the row for history,
with who released it and why, and frees the vehicle for a later
hold. A released hold cannot change.

The vehicle is keyed by plate text, the same identifier
transport routes use. When the yard register exists the vehicle
must be real (duplicate twins, a non-canonical register plate,
and unknown statuses fail closed); a retired vehicle takes no
new hold, while rewording or releasing an existing one stays
open as history-keeping. Releasing an orphan hold -- one whose
vehicle the register does not hold -- also stays open, as the
repair path. Dispatch, loading, and yard-move services enforce
the register through :func:`refuse_if_vehicle_held`; a database
from before the vehicle-hold migration has no table and uses
vehicles as before, while corrupt stored holds fail closed
rather than vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical plate, category, severity, reason, note,
review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two
active holds for one vehicle are likewise incoherent, because
placing refuses that shape and only a hand-restored row can
make it.

The mechanics live in the shared hold-service core; this module
keeps the vehicle wording, vocabularies, cleaners, and public
signatures, with the cleaners and field list importable for
the snapshot round.
"""

from __future__ import annotations

import sqlite3

from frostline import holds_operations, holds_service
from frostline.holds_common import MAX_ID, MAX_NOTE, MAX_REASON, SEVERITIES, STATUSES

Connection = sqlite3.Connection

__all__ = [
    "CATEGORIES",
    "FIELDS",
    "MAX_ID",
    "MAX_NOTE",
    "MAX_REASON",
    "SEVERITIES",
    "STATUSES",
    "check_vehicle_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_vehicle_held",
    "release_hold",
    "update_hold",
]


# The core definition and gate checks live in vehiclehold_core
# (split for size); re-exported here so callers see one
# vehicle-hold module. The operations below bind to _SPEC, so
# this import must stay above them.
from frostline.vehiclehold_core import _CLEANERS as _CLEANERS  # noqa: E402, PLC0414
from frostline.vehiclehold_core import (  # noqa: E402, F401
    _SPEC,
    CATEGORIES,
    FIELDS,
    _clean_category,
    _clean_id,
    _clean_note,
    _clean_reason,
    _clean_review_by,
    _clean_severity,
    check_vehicle_hold,
    refuse_if_vehicle_held,
)

# Get, update, and release name no register code, so they bind
# from the shared operations; place and list bind from the
# shared code operations, which rebuild the signature around
# vehicle_plate and the safety category default. The check
# stays the core's own, re-exported above.
_OPS = holds_service.hold_operations(_SPEC)
get_hold = _OPS.get_hold
update_hold = _OPS.update_hold
release_hold = _OPS.release_hold
_CODE_OPS = holds_operations.hold_code_operations(
    _SPEC,
    check=holds_service.check_hold,
    default_category="safety",
    list_=holds_service.list_holds,
    code_param="vehicle_plate",
    place=holds_service.place_hold,
    check_name="check_vehicle_hold",
)
place_hold = _CODE_OPS.place_hold
list_holds = _CODE_OPS.list_holds
