"""Risk register: identification, assessment, and review.

A risk moves ``identified`` -> ``assessed`` -> ``treating`` ->
``monitoring`` -> ``closed``, with ``accepted`` as the deliberate
decision to live with the residual score (still on the review
cycle, never a way to forget the risk). Registering a risk lives
in :mod:`frostline.risks_creation`; judging its residual
likelihood/impact and the review cycle live in
:mod:`frostline.risks_assessment`, controls, treatment
actions, and the workflow transitions live in
:mod:`frostline.risks_controls` and :mod:`frostline.risks_treatment`,
all re-exported here, and reports live in
:mod:`frostline.risks_reports`.

Every mutation writes an audit record inside the same write
transaction, and state transitions use guarded updates so two
operators racing the same risk cannot both win.
"""

from __future__ import annotations

import sqlite3

from frostline.chambers_common import Record, chamber_row
from frostline.risks_common import (
    BANDS,
    CATEGORIES,
    RISK_SELECT,
    STATUSES,
    risk_dict,
    risk_row,
    score_band,
)
from frostline.risks_controls import (
    add_control,
    get_control,
    list_controls,
    retire_control,
)
from frostline.risks_schema import require_risks_schema
from frostline.risks_treatment import (
    accept_risk,
    add_action,
    cancel_action,
    close_risk,
    complete_action,
    get_action,
    list_actions,
    reopen_risk,
    start_action,
    start_monitoring,
    start_treatment,
)
from frostline.sites_common import require_site
from frostline.validation import (
    pagination_params,
    require_choice,
    require_int_range,
    require_text,
    status_search_clauses,
    where_clause,
)

__all__ = [
    "accept_risk",
    "add_action",
    "add_control",
    "assess_risk",
    "cancel_action",
    "close_risk",
    "complete_action",
    "create_risk",
    "get_action",
    "get_control",
    "get_risk",
    "list_actions",
    "list_controls",
    "list_reviews",
    "list_risks",
    "reassign_owner",
    "reopen_risk",
    "retire_control",
    "review_risk",
    "score_band",
    "set_review_interval",
    "start_action",
    "start_monitoring",
    "start_treatment",
]

_BAND_RANGES = {"low": (1, 4), "medium": (5, 9), "high": (10, 14), "extreme": (15, 25)}


def get_risk(conn: sqlite3.Connection, number: str) -> Record:
    """One risk with its controls, treatment actions, and reviews."""
    require_risks_schema(conn)
    row = risk_row(conn, number)
    record = risk_dict(row)
    record["controls"] = list_controls(conn, str(row["number"]))
    record["actions"] = list_actions(conn, str(row["number"]))
    record["reviews"] = list_reviews(conn, str(row["number"]))
    return record


def list_risks(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    category: str | None = None,
    owner: str | None = None,
    site_code: str | None = None,
    chamber_code: str | None = None,
    band: str | None = None,
    min_score: int | None = None,
    search: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Record]:
    """Register list, highest effective score first.

    The effective score is the residual score once assessed and the
    inherent score before that, so unassessed risks rank by the
    exposure nobody has credited controls against yet.
    """
    require_risks_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=STATUSES,
        field="risk status",
        search=search,
        search_columns=("r.number", "r.title", "r.description"),
        status_column="r.status",
    )
    if category is not None:
        clauses.append("r.category = ?")
        params.append(require_choice(category, CATEGORIES, field="category"))
    if owner is not None:
        clauses.append("r.owner = ?")
        params.append(require_text(owner, field="owner"))
    if site_code is not None:
        clauses.append("r.site_id = ?")
        params.append(int(require_site(conn, site_code)["id"]))
    if chamber_code is not None:
        clauses.append("r.chamber_id = ?")
        params.append(int(chamber_row(conn, chamber_code)["id"]))
    if band is not None:
        low, high = _BAND_RANGES[require_choice(band, BANDS, field="band")]
        clauses.append("COALESCE(r.residual_score, r.inherent_score) BETWEEN ? AND ?")
        params.extend([low, high])
    if min_score is not None:
        clauses.append("COALESCE(r.residual_score, r.inherent_score) >= ?")
        params.append(require_int_range(min_score, field="minimum score", minimum=1, maximum=25))
    rows = conn.execute(
        f"{RISK_SELECT}{where_clause(clauses)} "
        "ORDER BY effective_score DESC, r.next_review_date, r.id LIMIT ? OFFSET ?",
        (*params, *pagination_params(limit, offset)),
    )
    return [risk_dict(row) for row in rows]


# Registration lives in risks_creation (split for size), which
# imports get_risk back from here; assessment and review live in
# risks_assessment and import the date helpers from here. Both are
# re-exported so callers see one risks module, creation first so
# the helpers exist before assessment asks for them.
from frostline.risks_creation import _clean_day as _clean_day  # noqa: E402, PLC0414, I001
from frostline.risks_creation import _plus_days as _plus_days  # noqa: E402, PLC0414
from frostline.risks_creation import create_risk  # noqa: E402
from frostline.risks_assessment import JudgeKwargs as JudgeKwargs  # noqa: E402, PLC0414
from frostline.risks_assessment import (  # noqa: E402
    assess_risk,
    list_reviews,
    reassign_owner,
    review_risk,
    set_review_interval,
)
