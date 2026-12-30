"""Shared constants and row helpers for the risk modules.

Risks are split across :mod:`frostline.risks` (register, assessment,
controls, treatment actions, workflow) and
:mod:`frostline.risks_reports` (heat map, overdue reviews and
actions, top risks). This module holds what they all need so no
module imports a sibling just to share a constant or the lookup.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline.chambers_common import Record, chamber_row
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.sites_common import require_site
from frostline.validation import require_code, require_int_range

CATEGORIES = (
    "temperature",
    "equipment",
    "safety",
    "quality",
    "security",
    "operational",
    "compliance",
    "environmental",
    "financial",
    "people",
)
STATUSES = ("identified", "assessed", "treating", "monitoring", "accepted", "closed")
CONTROL_KINDS = ("preventive", "detective", "corrective")
CONTROL_EFFECTIVENESS = ("effective", "partial", "ineffective", "untested")
CONTROL_STATUSES = ("active", "planned", "retired")
ACTION_STATUSES = ("open", "in_progress", "completed", "cancelled")
REVIEW_KINDS = ("assessment", "review")
BANDS = ("low", "medium", "high", "extreme")
TERMINAL_STATUSES = ("closed",)

# Score bands on the 5x5 matrix. The cut points are the common
# register convention: a score of 15 or more (a likely, major
# event) is extreme and belongs in front of management, while
# anything under 5 is low enough to monitor on the normal cycle.
_BAND_CEILINGS = ((4, "low"), (9, "medium"), (14, "high"), (25, "extreme"))

RISK_SELECT = (
    "SELECT r.*, s.code AS site_code, c.code AS chamber_code, "
    "COALESCE(r.residual_score, r.inherent_score) AS effective_score, "
    "(SELECT COUNT(*) FROM risk_actions a WHERE a.risk_id = r.id "
    "AND a.status IN ('open', 'in_progress')) AS open_action_count, "
    "(SELECT COUNT(*) FROM risk_actions a WHERE a.risk_id = r.id "
    "AND a.status = 'completed') AS completed_action_count, "
    "(SELECT COUNT(*) FROM risk_controls k WHERE k.risk_id = r.id "
    "AND k.status = 'active') AS active_control_count "
    "FROM risks r "
    "LEFT JOIN sites s ON s.id = r.site_id "
    "LEFT JOIN chambers c ON c.id = r.chamber_id "
)


def score_band(score: int) -> str:
    """Band name for a 1-25 matrix score."""
    checked = require_int_range(score, field="score", minimum=1, maximum=25)
    for ceiling, band in _BAND_CEILINGS:
        if checked <= ceiling:
            return band
    return "extreme"  # pragma: no cover - ceilings cover 1..25


def require_factor(value: int, *, field: str) -> int:
    """Validate one matrix factor (likelihood or impact), 1-5."""
    return require_int_range(value, field=field, minimum=1, maximum=5)


def risk_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = require_code(number, field="risk number")
    row: sqlite3.Row | None = conn.execute(
        RISK_SELECT + "WHERE r.number = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("risk", normalized)
    return row


def risk_dict(row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    record["inherent_band"] = score_band(int(record["inherent_score"]))
    residual = record["residual_score"]
    record["residual_band"] = score_band(int(residual)) if residual is not None else None
    record["effective_band"] = score_band(int(record["effective_score"]))
    return record


_audit = audit.entity_recorder("risk", "risk")


def require_not_closed(row: sqlite3.Row, *, verb: str) -> None:
    if str(row["status"]) in TERMINAL_STATUSES:
        raise StateError(f"risk {row['number']} is closed; it cannot {verb}")


def require_status(row: sqlite3.Row, allowed: tuple[str, ...], *, verb: str) -> None:
    if str(row["status"]) not in allowed:
        raise StateError(
            f"risk {row['number']} is {row['status']}; it cannot {verb} "
            f"(needs {' or '.join(allowed)})"
        )


def clean_optional_factor(value: int | None, *, field: str) -> int | None:
    if value is None:
        return None
    return require_factor(value, field=field)


def resolve_site_chamber(
    conn: sqlite3.Connection, *, site_code: str | None, chamber_code: str | None
) -> tuple[int | None, int | None]:
    """Resolve optional site/chamber codes to ids, deriving the site.

    A chamber that belongs to a site implies that site; naming a
    different site alongside it is a conflict, not an override.
    """
    chamber = chamber_row(conn, chamber_code) if chamber_code is not None else None
    site = require_site(conn, site_code) if site_code is not None else None
    chamber_site = chamber["site_id"] if chamber is not None else None
    if (
        chamber is not None
        and site is not None
        and chamber_site is not None
        and int(chamber_site) != int(site["id"])
    ):
        raise ConflictError(
            f"chamber {chamber['code']} belongs to a different site than {site['code']}"
        )
    site_id = int(site["id"]) if site is not None else chamber_site
    chamber_id = int(chamber["id"]) if chamber is not None else None
    return (int(site_id) if site_id is not None else None), chamber_id


def require_target_pair(
    likelihood: int | None, impact: int | None
) -> tuple[int | None, int | None]:
    """Treatment targets name both factors or neither."""
    clean_likelihood = clean_optional_factor(likelihood, field="target likelihood")
    clean_impact = clean_optional_factor(impact, field="target impact")
    if (clean_likelihood is None) != (clean_impact is None):
        raise ValidationError("target likelihood and target impact must be named together")
    return clean_likelihood, clean_impact
