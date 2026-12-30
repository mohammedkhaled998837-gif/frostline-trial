"""Site holds: which cold stores must not operate, and why.

A site hold is the register entry behind a simple operator
question -- may this site receive, dispatch, or transfer stock
today? Placing a hold records the category (safety,
maintenance, contamination, security, regulatory, other), how
severe the finding is (minor, major, critical), why the site
was fenced off, an optional note, and an optional review date.
It is the operations fence; closing the site is the separate
end-of-life state, and placing a hold never closes a site,
cancels a transfer, moves stock, or changes a chamber
assignment by itself. At most one hold per site is ``active``;
placing a second is a conflict naming the hold already in
force. Releasing keeps the row for history, with who released
it and why, and frees the site for a later hold. A released
hold cannot change.

The site is keyed by code text. When the site register exists
the site must be real (duplicate twins, a non-canonical
register code, and unknown statuses fail closed); a closed
site takes no new hold, while rewording or releasing an
existing one stays open as history-keeping. An inactive site
may still be held, so the fence is already in force when it
returns to service. Releasing an orphan hold -- one whose
site the register does not hold -- also stays open, as the
repair path. Receiving, dispatch, and transfer services
enforce the register through :func:`refuse_if_site_held`; a
database from before the site-hold migration has no table and
operates its sites as before, while corrupt stored holds fail
closed rather than vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical site code, category, severity, reason,
note, review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two
active holds for one site are likewise incoherent, because
placing refuses that shape and only a hand-restored row can
make it.

The mechanics live in the shared hold-service core; this module
keeps the site wording, vocabularies, cleaners, and public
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
from frostline.sitehold_schema import require_sitehold_schema, sitehold_present
from frostline.sites_common import SITE_STATUSES

Connection = sqlite3.Connection

CATEGORIES: tuple[str, ...] = (
    "safety",
    "maintenance",
    "contamination",
    "security",
    "regulatory",
    "other",
)
FIELDS = hold_fields("site_code", "category", "severity", "reason", "note", "review_by")

__all__ = [
    "CATEGORIES",
    "FIELDS",
    "MAX_ID",
    "MAX_NOTE",
    "MAX_REASON",
    "SEVERITIES",
    "STATUSES",
    "check_site_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_site_held",
    "release_hold",
    "update_hold",
]

_CLEANERS = hold_cleaners(
    label="site hold",
    incoherent_label="site hold",
    categories=CATEGORIES,
    code_field="site_code",
    code_label="site code",
    fields=FIELDS,
)


_SPEC = holds_service.hold_register(
    table="site_holds",
    code_field="site_code",
    code_label="site code",
    label="site hold",
    key_noun="site",
    register_noun="site",
    hold_kind="operations",
    refuse_tail="this site must not receive, dispatch, or transfer stock",
    status_label="site hold status",
    register_table="sites",
    register_statuses=SITE_STATUSES,
    blocked_status="closed",
    judge_all_rows=True,
    require_schema=require_sitehold_schema,
    schema_present=sitehold_present,
    cleaners=_CLEANERS,
    audit=audit.entity_recorder("site_hold", "site_hold"),
)


# Get, update, and release name no register code, so they bind
# from the shared operations; place, list, and check bind from
# the shared code operations, which rebuild the signature
# around site_code and the safety category default.
get_hold, update_hold, release_hold, place_hold, list_holds, check_site_hold = (
    holds_service.bind_hold_operations(
        _SPEC, code_param="site_code", check_name="check_site_hold", default_category="safety"
    )
)


def refuse_if_site_held(conn: Connection, site_code: str) -> None:
    """Refuse operating a site under a hold.

    For receiving, dispatch, and transfer services to call
    inside their transaction. A database from before the
    site-hold migration has no table and operates its sites as
    before; when the table exists its rows are judged
    fail-closed, so a corrupt stored hold blocks rather than
    vanishing. The site code is judged and canonicalised here,
    so a lookalike spelling cannot slip past the register.
    """
    holds_service.refuse_if_held(_SPEC, conn, site_code)
