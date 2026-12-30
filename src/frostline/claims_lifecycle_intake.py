"""Claim intake: submission and the move under review.

The front of the path in :mod:`frostline.claims_lifecycle` --
``draft -> submitted -> under_review`` -- plus the transition and
stamping helpers every later step shares. Split from the lifecycle
module; the names are re-exported there so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.claims_common import _audit, _claim_dict, _claim_row, _claimed_cents
from frostline.claims_schema import require_claims_schema
from frostline.errors import StateError, ValidationError
from frostline.timeutil import now_ts


def _transition(
    conn: sqlite3.Connection,
    number: str,
    *,
    allowed: tuple[str, ...],
    action: str,
) -> sqlite3.Row:
    claim = _claim_row(conn, number)
    if claim["status"] not in allowed:
        raise StateError(
            f"claim {claim['number']} is {claim['status']}; it cannot be {action} "
            f"from that state (expected {' or '.join(allowed)})"
        )
    return claim


def _stamp(
    conn: sqlite3.Connection, claim_id: int, assignments: str, values: tuple[Any, ...]
) -> None:
    conn.execute(
        f"UPDATE insurance_claims SET {assignments}, updated_at = ? WHERE id = ?",  # noqa: S608
        (*values, now_ts(), claim_id),
    )


def submit_claim(
    conn: sqlite3.Connection, number: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Submit a draft claim; it needs lines declaring a positive loss."""
    require_claims_schema(conn)
    with db.transaction(conn):
        claim = _transition(conn, number, allowed=("draft",), action="submitted")
        claimed = _claimed_cents(conn, int(claim["id"]))
        if claimed <= 0:
            raise ValidationError(
                f"claim {claim['number']} declares no loss; add lines with a "
                "positive value before submitting"
            )
        stamp = now_ts()
        _stamp(conn, int(claim["id"]), "status = 'submitted', submitted_at = ?", (stamp,))
        _audit(
            conn,
            actor,
            "claims.claim.submit",
            "insurance_claim",
            claim["number"],
            {"claimed_cents": claimed},
        )
        return _claim_dict(conn, _claim_row(conn, str(claim["number"])))


def start_review(
    conn: sqlite3.Connection, number: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Move a submitted claim under insurer review."""
    require_claims_schema(conn)
    with db.transaction(conn):
        claim = _transition(conn, number, allowed=("submitted",), action="reviewed")
        _stamp(conn, int(claim["id"]), "status = 'under_review'", ())
        _audit(conn, actor, "claims.claim.review", "insurance_claim", claim["number"], {})
        return _claim_dict(conn, _claim_row(conn, str(claim["number"])))
