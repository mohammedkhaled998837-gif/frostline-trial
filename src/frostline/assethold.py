"""Asset holds: which fixed assets must not be used, and why.

An asset hold is the register entry behind a simple operator
question -- may this compressor, forklift, or vehicle be
operated, moved, or relied on today? Placing a hold records
the category (safety, maintenance, damage, security,
inspection, other), how severe the finding is (minor, major,
critical), why the asset was fenced off, an optional note, and
an optional review date. It is the service fence; disposal is
the separate end-of-life state, and placing a hold never
disposes of, transfers, or revalues anything by itself. At
most one hold per asset is ``active``; placing a second is a
conflict naming the hold already in force. Releasing keeps
the row for history, with who released it and why, and frees
the asset for a later hold. A released hold cannot change.

The asset is keyed by code text. When the fixed-asset
register exists the asset must be real (duplicate twins, a
non-canonical register code, and unknown statuses fail
closed); a disposed asset takes no new hold, while rewording
or releasing an existing one stays open as history-keeping.
Releasing an orphan hold -- one whose asset the register does
not hold -- also stays open, as the repair path. Operating,
transfer, and maintenance services enforce the register
through :func:`refuse_if_asset_held`; a database from before
the asset-hold migration has no table and uses assets as
before, while corrupt stored holds fail closed rather than
vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical asset code, category, severity, reason,
note, review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two
active holds for one asset are likewise incoherent, because
placing refuses that shape and only a hand-restored row can
make it.

The mechanics live in the shared hold-service core; this module
keeps the asset wording, vocabularies, cleaners, and public
signatures, with the cleaners and field list importable for
the snapshot round.
"""

from __future__ import annotations

import sqlite3

from frostline import audit, holds_service
from frostline.assethold_schema import assethold_present, require_assethold_schema
from frostline.assets_reads import STATUSES as ASSET_STATUSES
from frostline.holds_common import (
    MAX_ID,
    MAX_NOTE,
    MAX_REASON,
    SEVERITIES,
    STATUSES,
    hold_cleaners,
    hold_fields,
)

Connection = sqlite3.Connection

CATEGORIES: tuple[str, ...] = (
    "safety",
    "maintenance",
    "damage",
    "security",
    "inspection",
    "other",
)
FIELDS = hold_fields("asset_code", "category", "severity", "reason", "note", "review_by")

__all__ = [
    "CATEGORIES",
    "FIELDS",
    "MAX_ID",
    "MAX_NOTE",
    "MAX_REASON",
    "SEVERITIES",
    "STATUSES",
    "check_asset_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_asset_held",
    "release_hold",
    "update_hold",
]

_CLEANERS = hold_cleaners(
    label="asset hold",
    incoherent_label="asset hold",
    categories=CATEGORIES,
    code_field="asset_code",
    code_label="asset code",
    fields=FIELDS,
)


_SPEC = holds_service.hold_register(
    table="asset_holds",
    code_field="asset_code",
    code_label="asset code",
    label="asset hold",
    key_noun="asset",
    register_noun="asset",
    hold_kind="service",
    refuse_tail="the asset must not be operated, moved, or relied on",
    status_label="asset hold status",
    register_table="fixed_assets",
    register_statuses=ASSET_STATUSES,
    blocked_status="disposed",
    judge_all_rows=True,
    require_schema=require_assethold_schema,
    schema_present=assethold_present,
    cleaners=_CLEANERS,
    audit=audit.entity_recorder("asset_hold", "asset_hold"),
)


# Get, update, and release name no register code, so they bind
# from the shared operations; place, list, and check bind from
# the shared code operations, which rebuild the signature
# around asset_code and the safety category default.
get_hold, update_hold, release_hold, place_hold, list_holds, check_asset_hold = (
    holds_service.bind_hold_operations(
        _SPEC, code_param="asset_code", check_name="check_asset_hold", default_category="safety"
    )
)


def refuse_if_asset_held(conn: Connection, asset_code: str) -> None:
    """Refuse using an asset under a hold.

    For operating, transfer, and maintenance services to call
    inside their transaction. A database from before the
    asset-hold migration has no table and uses assets as
    before; when the table exists its rows are judged
    fail-closed, so a corrupt stored hold blocks rather than
    vanishing. The asset code is judged and canonicalised
    here, so a lookalike spelling cannot slip past the register.
    """
    holds_service.refuse_if_held(_SPEC, conn, asset_code)
