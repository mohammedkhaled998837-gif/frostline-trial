"""Supplier quality holds: which suppliers are fenced off, and why.

A quality hold is the register entry behind a simple operator
question -- may we place new orders with this supplier today?
Placing a hold records the category (quality, contamination,
temperature, documentation, audit, other), how severe the
finding is (minor, major, critical), why the supplier was fenced
off, an optional note, and an optional review date. At most one
hold per supplier is ``active``; placing a second is a conflict
naming the hold already in force. Releasing keeps the row for
history, with who released it and why, and frees the supplier
for a later hold. A released hold cannot change.

The supplier is keyed by code text. When the supplier register
exists the supplier must be real (duplicate twins, a
non-canonical register code, and unknown statuses fail closed);
a closed supplier takes no new hold,
while rewording or releasing an existing one stays open as
history-keeping. Releasing an orphan hold -- one whose supplier
the register does not hold -- also stays open, as the repair
path. Purchasing services enforce the register through
:func:`refuse_if_on_quality_hold`; a database from before the
supplier-hold migration has no table and orders as before, while
corrupt stored holds fail closed rather than vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical supplier code, category, severity, reason,
note, review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two active
holds for one supplier are likewise incoherent, because placing
refuses that shape and only a hand-restored row can make it.
"""

from __future__ import annotations

import sqlite3

from frostline import audit, holds_operations, holds_service
from frostline.holds_common import MAX_NOTE, MAX_REASON, SEVERITIES, STATUSES
from frostline.supplierhold_common import _CLEANERS, CATEGORIES, FIELDS
from frostline.supplierhold_schema import require_supplierhold_schema, supplierhold_present

Connection = sqlite3.Connection

__all__ = [
    "CATEGORIES",
    "FIELDS",
    "MAX_NOTE",
    "MAX_REASON",
    "SEVERITIES",
    "STATUSES",
    "check_supplier_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_on_quality_hold",
    "release_hold",
    "update_hold",
]

_SPEC = holds_service.hold_register(
    table="supplier_quality_holds",
    code_field="supplier_code",
    code_label="supplier code",
    label="supplier quality hold",
    key_noun="supplier",
    register_noun="supplier",
    hold_kind="quality",
    refuse_tail="new orders must not be placed",
    status_label="supplier hold status",
    register_table="suppliers",
    register_statuses=("active", "closed"),
    blocked_status="closed",
    judge_all_rows=True,
    require_schema=require_supplierhold_schema,
    schema_present=supplierhold_present,
    cleaners=_CLEANERS,
    audit=audit.entity_recorder("supplier_quality_hold", "supplier_hold"),
)


# Get, update, and release name no register code, so they bind
# from the shared operations; place, list, and check bind from
# the shared code operations, which rebuild the signature
# around supplier_code and the quality category default.
_OPS = holds_service.hold_operations(_SPEC)
get_hold = _OPS.get_hold
update_hold = _OPS.update_hold
release_hold = _OPS.release_hold
_CODE_OPS = holds_operations.hold_code_operations(
    _SPEC,
    code_param="supplier_code",
    place=holds_service.place_hold,
    check_name="check_supplier_hold",
    list_=holds_service.list_holds,
    default_category="quality",
    check=holds_service.check_hold,
)
place_hold = _CODE_OPS.place_hold
list_holds = _CODE_OPS.list_holds
check_supplier_hold = _CODE_OPS.check_hold


def refuse_if_on_quality_hold(conn: Connection, supplier_code: str) -> None:
    """Refuse new orders for a supplier under a quality hold.

    For purchasing services to call inside their transaction. A
    database from before the supplier-hold migration has no table
    and orders as before; when the table exists its rows are
    judged fail-closed, so a corrupt stored hold blocks rather
    than vanishing. The supplier code is judged and canonicalised
    here, so a lookalike spelling cannot slip past the register.
    """
    holds_service.refuse_if_held(_SPEC, conn, supplier_code)
