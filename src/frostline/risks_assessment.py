"""Risk assessment and review: judging the residual score.

Split from :mod:`frostline.risks` (registration and the register
list) at the assessment seam; ``risks`` re-exports these names so
callers see one module. The first assessment credits the controls
in place; each periodic review re-judges the residual factors and
reschedules the next review one interval out. Owner reassignment
and review-interval changes live here too because both are part of
keeping the review cycle honest.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import TYPE_CHECKING, TypedDict

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError, ValidationError
from frostline.risks_common import (
    _audit,
    require_factor,
    require_not_closed,
    risk_row,
    score_band,
)
from frostline.risks_schema import require_risks_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_int_range, require_text

if TYPE_CHECKING:
    from typing_extensions import Unpack


def _record_assessment(
    conn: sqlite3.Connection,
    number: str,
    *,
    kind: str,
    likelihood: int,
    impact: int,
    reviewer: str,
    note: str,
    reviewed_on: str | None,
    actor: str | None,
) -> Record:
    require_risks_schema(conn)
    clean_likelihood = require_factor(likelihood, field="likelihood")
    clean_impact = require_factor(impact, field="impact")
    clean_reviewer = optional_text(reviewer, field="reviewer")
    clean_note = optional_text(note, field="note", max_length=2000)
    reviewed = _clean_day(reviewed_on, field="reviewed on")
    with db_module.transaction(conn):
        row = risk_row(conn, number)
        require_not_closed(row, verb="be assessed" if kind == "assessment" else "be reviewed")
        if kind == "assessment" and row["residual_score"] is not None:
            raise StateError(f"risk {row['number']} is already assessed; record a review instead")
        if kind == "review" and row["residual_score"] is None:
            raise StateError(f"risk {row['number']} is not assessed yet; assess it first")
        if reviewed.isoformat() < str(row["identified_on"]):
            raise ValidationError("reviewed on must not precede the identification date")
        if str(row["last_reviewed_on"]) and reviewed.isoformat() < str(row["last_reviewed_on"]):
            raise ValidationError("reviewed on must not precede the previous review")
        next_review = _plus_days(
            reviewed, int(row["review_interval_days"]), field="next review date"
        )
        score = clean_likelihood * clean_impact
        new_status = "assessed" if str(row["status"]) == "identified" else str(row["status"])
        conn.execute(
            "UPDATE risks SET residual_likelihood = ?, residual_impact = ?, "
            "residual_score = ?, status = ?, last_reviewed_on = ?, "
            "next_review_date = ?, updated_at = ? WHERE id = ?",
            (
                clean_likelihood,
                clean_impact,
                score,
                new_status,
                reviewed.isoformat(),
                next_review.isoformat(),
                now_ts(),
                row["id"],
            ),
        )
        conn.execute(
            "INSERT INTO risk_reviews (risk_id, kind, likelihood, impact, score, "
            "reviewer, note, reviewed_on, next_review_date, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row["id"],
                kind,
                clean_likelihood,
                clean_impact,
                score,
                clean_reviewer,
                clean_note,
                reviewed.isoformat(),
                next_review.isoformat(),
                now_ts(),
            ),
        )
        band = score_band(score)
        _audit(conn, actor, kind, row["number"], {"residual_score": score, "band": band})
    return get_risk(conn, number)


class JudgeKwargs(TypedDict, total=False):
    """Optional context shared by assessment and review."""

    reviewer: str
    note: str
    reviewed_on: str | None
    actor: str | None


def _judge(
    conn: sqlite3.Connection,
    number: str,
    *,
    kind: str,
    likelihood: int,
    impact: int,
    kwargs: JudgeKwargs,
) -> Record:
    return _record_assessment(
        conn,
        number,
        kind=kind,
        likelihood=likelihood,
        impact=impact,
        reviewer=kwargs.get("reviewer", ""),
        note=kwargs.get("note", ""),
        reviewed_on=kwargs.get("reviewed_on"),
        actor=kwargs.get("actor"),
    )


def assess_risk(
    conn: sqlite3.Connection,
    number: str,
    *,
    likelihood: int,
    impact: int,
    **kwargs: Unpack[JudgeKwargs],
) -> Record:
    """First residual assessment, crediting the controls in place."""
    return _judge(
        conn, number, kind="assessment", likelihood=likelihood, impact=impact, kwargs=kwargs
    )


def review_risk(
    conn: sqlite3.Connection,
    number: str,
    *,
    likelihood: int,
    impact: int,
    **kwargs: Unpack[JudgeKwargs],
) -> Record:
    """Periodic review: re-judge the residual factors and reschedule."""
    return _judge(conn, number, kind="review", likelihood=likelihood, impact=impact, kwargs=kwargs)


def list_reviews(conn: sqlite3.Connection, number: str) -> list[Record]:
    require_risks_schema(conn)
    row = risk_row(conn, number)
    rows = conn.execute(
        "SELECT * FROM risk_reviews WHERE risk_id = ? ORDER BY reviewed_on, id",
        (row["id"],),
    )
    return [dict(entry) for entry in rows]


def reassign_owner(
    conn: sqlite3.Connection, number: str, *, owner: str, actor: str | None = None
) -> Record:
    clean_owner = require_text(owner, field="owner")
    require_risks_schema(conn)
    with db_module.transaction(conn):
        row = risk_row(conn, number)
        require_not_closed(row, verb="change owner")
        conn.execute(
            "UPDATE risks SET owner = ?, updated_at = ? WHERE id = ?",
            (clean_owner, now_ts(), row["id"]),
        )
        detail = {"owner": clean_owner, "previous_owner": row["owner"]}
        _audit(conn, actor, "owner", row["number"], detail)
    return get_risk(conn, number)


def set_review_interval(
    conn: sqlite3.Connection, number: str, *, days: int, actor: str | None = None
) -> Record:
    """Change the review cadence and reschedule from the last review.

    The next review is recomputed from the last review (or the
    identification date before any review), so shortening the
    interval can honestly make a risk overdue at once.
    """
    clean_days = require_int_range(days, field="review interval days", minimum=1, maximum=1825)
    require_risks_schema(conn)
    with db_module.transaction(conn):
        row = risk_row(conn, number)
        require_not_closed(row, verb="change review interval")
        anchor = date.fromisoformat(str(row["last_reviewed_on"]) or str(row["identified_on"]))
        next_review = _plus_days(anchor, clean_days, field="next review date")
        conn.execute(
            "UPDATE risks SET review_interval_days = ?, next_review_date = ?, "
            "updated_at = ? WHERE id = ?",
            (clean_days, next_review.isoformat(), now_ts(), row["id"]),
        )
        detail = {"days": clean_days, "next_review_date": next_review.isoformat()}
        _audit(conn, actor, "review_interval", row["number"], detail)
    return get_risk(conn, number)


# Imported here, not at module level: risks re-exports the names
# above, so a top-level import of its helpers would cycle.
from frostline.risks import _clean_day, _plus_days, get_risk  # noqa: E402
