"""Risk reports: heat map, overdue reviews/actions, top risks.

Read-only. The heat map judges each risk by its *effective* score --
residual once assessed, inherent before that -- because an
unassessed risk has not earned any credit for its controls yet; the
unassessed count is reported separately so that judgement is never
hidden. Closed risks are excluded unless asked for: the register's
job is the exposure still being carried.
"""

from __future__ import annotations

import sqlite3
from datetime import date

from frostline.chambers_common import Record, chamber_row
from frostline.errors import ValidationError
from frostline.render import row_to_dict
from frostline.risks_common import (
    BANDS,
    CATEGORIES,
    RISK_SELECT,
    STATUSES,
    risk_dict,
    score_band,
)
from frostline.risks_schema import require_risks_schema
from frostline.sites_common import require_site
from frostline.timeutil import today_utc
from frostline.validation import capped_limit, require_choice, require_date, require_text


def _scope_clauses(
    conn: sqlite3.Connection,
    *,
    site_code: str | None,
    chamber_code: str | None,
    category: str | None,
    include_closed: bool,
) -> tuple[list[str], list[object]]:
    clauses: list[str] = []
    params: list[object] = []
    if not include_closed:
        clauses.append("r.status <> 'closed'")
    if site_code is not None:
        clauses.append("r.site_id = ?")
        params.append(int(require_site(conn, site_code)["id"]))
    if chamber_code is not None:
        clauses.append("r.chamber_id = ?")
        params.append(int(chamber_row(conn, chamber_code)["id"]))
    if category is not None:
        clauses.append("r.category = ?")
        params.append(require_choice(category, CATEGORIES, field="category"))
    return clauses, params


def _matrix(rows: list[sqlite3.Row], likelihood_key: str, impact_key: str) -> list[Record]:
    """5x5 counts, likelihood descending, impacts 1-5 across."""
    counts = {(likelihood, impact): 0 for likelihood in range(1, 6) for impact in range(1, 6)}
    for row in rows:
        likelihood = row[likelihood_key]
        impact = row[impact_key]
        if likelihood is not None and impact is not None:
            counts[(int(likelihood), int(impact))] += 1
    return [
        {
            "likelihood": likelihood,
            "impact_1": counts[(likelihood, 1)],
            "impact_2": counts[(likelihood, 2)],
            "impact_3": counts[(likelihood, 3)],
            "impact_4": counts[(likelihood, 4)],
            "impact_5": counts[(likelihood, 5)],
            "total": sum(counts[(likelihood, impact)] for impact in range(1, 6)),
        }
        for likelihood in range(5, 0, -1)
    ]


def heat_map(
    conn: sqlite3.Connection,
    *,
    site_code: str | None = None,
    chamber_code: str | None = None,
    category: str | None = None,
    include_closed: bool = False,
) -> Record:
    """Matrix counts and band totals for the register in scope.

    ``matrix`` places each risk by its effective factors (residual
    once assessed, inherent before), ``inherent_matrix`` shows the
    pre-control picture for comparison, and ``by_band`` counts
    effective scores. Every category, status, and band appears
    (zero when none) so period-over-period comparisons line up.
    """
    require_risks_schema(conn)
    if not isinstance(include_closed, bool):
        raise ValidationError(f"include closed must be true or false, got {include_closed!r}")
    clauses, params = _scope_clauses(
        conn,
        site_code=site_code,
        chamber_code=chamber_code,
        category=category,
        include_closed=include_closed,
    )
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        "SELECT r.category, r.status, r.inherent_likelihood, r.inherent_impact, "  # noqa: S608
        "r.inherent_score, r.residual_likelihood, r.residual_impact, r.residual_score, "
        "COALESCE(r.residual_likelihood, r.inherent_likelihood) AS eff_likelihood, "
        "COALESCE(r.residual_impact, r.inherent_impact) AS eff_impact, "
        "COALESCE(r.residual_score, r.inherent_score) AS effective_score "
        f"FROM risks r {where}",
        params,
    ).fetchall()
    by_category = dict.fromkeys(CATEGORIES, 0)
    by_status = dict.fromkeys(STATUSES, 0)
    by_band = dict.fromkeys(BANDS, 0)
    unassessed = 0
    for row in rows:
        by_category[str(row["category"])] += 1
        by_status[str(row["status"])] += 1
        by_band[score_band(int(row["effective_score"]))] += 1
        if row["residual_score"] is None:
            unassessed += 1
    return {
        "total": len(rows),
        "unassessed_count": unassessed,
        "include_closed": include_closed,
        "matrix": _matrix(rows, "eff_likelihood", "eff_impact"),
        "inherent_matrix": _matrix(rows, "inherent_likelihood", "inherent_impact"),
        "by_band": by_band,
        "by_category": by_category,
        "by_status": by_status,
    }


def _overdue_scope(
    *, as_of: str | None, owner: str | None, owner_column: str
) -> tuple[date, list[str], list[object]]:
    """As-of day plus the owner filter shared by the overdue reports."""
    day = require_date(as_of, field="as of") if as_of is not None else today_utc()
    clauses: list[str] = []
    params: list[object] = []
    if owner is not None:
        clauses.append(f"{owner_column} = ?")
        params.append(require_text(owner, field="owner"))
    return day, clauses, params


def overdue_reviews(
    conn: sqlite3.Connection,
    *,
    as_of: str | None = None,
    owner: str | None = None,
) -> Record:
    """Risks past their next review date, highest exposure first.

    Accepted risks stay on the list: acceptance without review is
    how a register quietly stops meaning anything. A review due
    exactly on ``as_of`` is not overdue yet.
    """
    require_risks_schema(conn)
    day, clauses, params = _overdue_scope(as_of=as_of, owner=owner, owner_column="r.owner")
    clauses = ["r.status <> 'closed'", "r.next_review_date < ?", *clauses]
    params = [day.isoformat(), *params]
    rows = conn.execute(
        f"{RISK_SELECT}WHERE {' AND '.join(clauses)} "
        "ORDER BY effective_score DESC, r.next_review_date, r.id",
        params,
    ).fetchall()
    risks = []
    for row in rows:
        record = risk_dict(row)
        record["days_overdue"] = (day - date.fromisoformat(str(row["next_review_date"]))).days
        risks.append(record)
    return {"as_of": day.isoformat(), "overdue_count": len(risks), "risks": risks}


def overdue_actions(
    conn: sqlite3.Connection,
    *,
    as_of: str | None = None,
    owner: str | None = None,
) -> Record:
    """Treatment actions past due, on the highest risks first."""
    require_risks_schema(conn)
    day, clauses, params = _overdue_scope(as_of=as_of, owner=owner, owner_column="a.owner")
    clauses = ["a.status IN ('open', 'in_progress')", "a.due_date < ?", *clauses]
    params = [day.isoformat(), *params]
    rows = conn.execute(
        "SELECT a.*, r.number AS risk_number, r.title AS risk_title, "  # noqa: S608
        "r.status AS risk_status, "
        "COALESCE(r.residual_score, r.inherent_score) AS risk_effective_score "
        "FROM risk_actions a JOIN risks r ON r.id = a.risk_id "
        f"WHERE {' AND '.join(clauses)}",
        params,
    ).fetchall()
    actions = []
    for row in rows:
        record = row_to_dict(row)
        record["days_overdue"] = (day - date.fromisoformat(str(row["due_date"]))).days
        actions.append(record)
    actions.sort(
        key=lambda r: (-int(r["risk_effective_score"]), -int(r["days_overdue"]), int(r["id"]))
    )
    return {"as_of": day.isoformat(), "overdue_count": len(actions), "actions": actions}


def top_risks(conn: sqlite3.Connection, *, limit: int = 10) -> Record:
    """The highest effective scores still being carried."""
    require_risks_schema(conn)
    clean_limit = capped_limit(limit, maximum=100)
    rows = conn.execute(
        f"{RISK_SELECT}WHERE r.status <> 'closed' "
        "ORDER BY effective_score DESC, r.next_review_date, r.id LIMIT ?",
        (clean_limit,),
    ).fetchall()
    return {"risks": [risk_dict(row) for row in rows]}
