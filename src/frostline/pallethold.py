"""Pallet holds: which pallet pools must not be issued, and why.

A pallet hold is the register entry behind a simple operator
question -- may pallets of this type be issued, exchanged, or
loaded today? Placing a hold records the category (safety,
damage, contamination, inspection, documentation, other), how
severe the finding is (minor, major, critical), why the pool
was fenced off, an optional note, and an optional review date.
It is the pool fence; retiring the pallet type is the separate
end-of-life state that freezes its deposit terms, and placing
a hold never retires a type, writes pallets off, moves stock,
or forgives a customer balance by itself. At most one hold
per pallet type is ``active``; placing a second is a conflict
naming the hold already in force. Releasing keeps the row for
history, with who released it and why, and frees the pool for
a later hold. A released hold cannot change.

The pallet type is keyed by code text. When the pallet-type
register exists the type must be real (duplicate twins, a
non-canonical register code, and unknown statuses fail
closed); a retired type takes no new hold, while rewording or
releasing an existing one stays open as history-keeping.
Releasing an orphan hold -- one whose type the register does
not hold -- also stays open, as the repair path. Issue,
exchange, and loading services enforce the register through
:func:`refuse_if_pallet_held`; a database from before the
pallet-hold migration has no table and issues pallets as
before, while corrupt stored holds fail closed rather than
vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical pallet code, category, severity, reason,
note, review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two
active holds for one pallet type are likewise incoherent,
because placing refuses that shape and only a hand-restored
row can make it.

The mechanics live in the shared hold-service core; this module
keeps the pallet wording, vocabularies, cleaners, and public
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
from frostline.pallethold_schema import pallethold_present, require_pallethold_schema
from frostline.pallets_common import TYPE_STATUSES

Connection = sqlite3.Connection

CATEGORIES: tuple[str, ...] = (
    "safety",
    "damage",
    "contamination",
    "inspection",
    "documentation",
    "other",
)
FIELDS = hold_fields("pallet_code", "category", "severity", "reason", "note", "review_by")

__all__ = [
    "CATEGORIES",
    "FIELDS",
    "MAX_ID",
    "MAX_NOTE",
    "MAX_REASON",
    "SEVERITIES",
    "STATUSES",
    "check_pallet_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_pallet_held",
    "release_hold",
    "update_hold",
]

_CLEANERS = hold_cleaners(
    label="pallet hold",
    incoherent_label="pallet hold",
    categories=CATEGORIES,
    code_field="pallet_code",
    code_label="pallet code",
    fields=FIELDS,
)


_SPEC = holds_service.hold_register(
    table="pallet_holds",
    code_field="pallet_code",
    code_label="pallet code",
    label="pallet hold",
    key_noun="pallet",
    register_noun="pallet type",
    hold_kind="pool",
    refuse_tail="pallets of this type must not be issued, exchanged, or loaded",
    status_label="pallet hold status",
    register_table="pallet_types",
    register_statuses=TYPE_STATUSES,
    blocked_status="retired",
    judge_all_rows=True,
    require_schema=require_pallethold_schema,
    schema_present=pallethold_present,
    cleaners=_CLEANERS,
    audit=audit.entity_recorder("pallet_hold", "pallet_hold"),
)


# Get, update, and release name no register code, so they bind
# from the shared operations; place, list, and check bind from
# the shared code operations, which rebuild the signature
# around pallet_code and the safety category default.
get_hold, update_hold, release_hold, place_hold, list_holds, check_pallet_hold = (
    holds_service.bind_hold_operations(
        _SPEC, code_param="pallet_code", check_name="check_pallet_hold", default_category="safety"
    )
)


def refuse_if_pallet_held(conn: Connection, pallet_code: str) -> None:
    """Refuse issuing pallets of a type under a hold.

    For issue, exchange, and loading services to call inside
    their transaction. A database from before the pallet-hold
    migration has no table and issues pallets as before; when
    the table exists its rows are judged fail-closed, so a
    corrupt stored hold blocks rather than vanishing. The
    pallet code is judged and canonicalised here, so a
    lookalike spelling cannot slip past the register.
    """
    holds_service.refuse_if_held(_SPEC, conn, pallet_code)
