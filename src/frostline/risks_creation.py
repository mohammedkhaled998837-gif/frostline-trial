"""Risk registration: creating a risk in ``identified`` status.

Split from :mod:`frostline.risks` (the register list and single-risk
read) at the creation seam; ``risks`` re-exports these names so
callers see one module. The date helpers live here because creation
is their first user, and assessment imports them back through
``risks``.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import ValidationError
from frostline.numbering import next_document_number
from frostline.risks_common import CATEGORIES, _audit, require_factor, resolve_site_chamber
from frostline.risks_schema import require_risks_schema
from frostline.timeutil import now_ts, today_utc
from frostline.validation import (
    optional_text,
    require_choice,
    require_date,
    require_int_range,
    require_text,
)


def _plus_days(day: date, days: int, *, field: str) -> date:
    try:
        return day + timedelta(days=days)
    except OverflowError:
        raise ValidationError(f"{field} runs past the end of the calendar") from None


def _clean_day(value: str | None, *, field: str) -> date:
    if value is None:
        return today_utc()
    day = require_date(value, field=field)
    if day > today_utc():
        raise ValidationError(f"{field} must not be in the future, got {day}")
    return day


def create_risk(
    conn: sqlite3.Connection,
    *,
    category: str,
    title: str,
    likelihood: int,
    impact: int,
    owner: str,
    description: str = "",
    cause: str = "",
    consequence: str = "",
    site_code: str | None = None,
    chamber_code: str | None = None,
    identified_by: str = "",
    identified_on: str | None = None,
    review_interval_days: int = 90,
    actor: str | None = None,
) -> Record:
    """Register a new risk in ``identified`` status.

    Likelihood and impact are the inherent (pre-control) factors.
    Site and chamber are optional links; when only a chamber is
    named and that chamber belongs to a site, the site is derived,
    and naming a site that disagrees with the chamber's is a
    conflict. The first review falls due one interval after the
    identification date whether or not assessment happens first, so
    an unassessed risk still surfaces on the overdue list.
    """
    require_risks_schema(conn)
    clean_category = require_choice(category, CATEGORIES, field="category")
    clean_title = require_text(title, field="title")
    clean_owner = require_text(owner, field="owner")
    clean_likelihood = require_factor(likelihood, field="likelihood")
    clean_impact = require_factor(impact, field="impact")
    clean_interval = require_int_range(
        review_interval_days, field="review interval days", minimum=1, maximum=1825
    )
    identified = _clean_day(identified_on, field="identified on")
    next_review = _plus_days(identified, clean_interval, field="next review date")
    with db_module.transaction(conn):
        site_id, chamber_id = resolve_site_chamber(
            conn, site_code=site_code, chamber_code=chamber_code
        )
        number = next_document_number(conn, prefix="RSK", table="risks")
        moment = now_ts()
        conn.execute(
            "INSERT INTO risks (number, category, status, title, description, "
            "cause, consequence, site_id, chamber_id, owner, identified_by, "
            "identified_on, inherent_likelihood, inherent_impact, inherent_score, "
            "review_interval_days, next_review_date, created_at, updated_at) "
            "VALUES (?, ?, 'identified', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                number,
                clean_category,
                clean_title,
                optional_text(description, field="description", max_length=2000),
                optional_text(cause, field="cause", max_length=2000),
                optional_text(consequence, field="consequence", max_length=2000),
                site_id,
                chamber_id,
                clean_owner,
                optional_text(identified_by, field="identified by"),
                identified.isoformat(),
                clean_likelihood,
                clean_impact,
                clean_likelihood * clean_impact,
                clean_interval,
                next_review.isoformat(),
                moment,
                moment,
            ),
        )
        detail = {
            "category": clean_category,
            "inherent_score": clean_likelihood * clean_impact,
            "owner": clean_owner,
        }
        _audit(conn, actor, "create", number, detail)
    return get_risk(conn, number)


# Imported here, not at module level: risks re-exports the names
# above, so a top-level import of its read would cycle.
from frostline.risks import get_risk  # noqa: E402
