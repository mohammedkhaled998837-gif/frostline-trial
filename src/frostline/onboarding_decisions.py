"""Case-decision lifecycle for onboarding cases.

Split from :mod:`frostline.onboarding` at the workflow seam; the
public names are re-exported there so callers keep one import.

A case walks ``draft -> in_review -> approved``. Submission needs
the required paper in hand; approval, reinstatement, and periodic
review additionally need it verified (or waived) and unexpired, and
stamp the next review date. Rejection is terminal and frees the
customer to open a fresh case; suspension parks an approved case
until its paper is current again.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from frostline.db import transaction
from frostline.errors import StateError
from frostline.onboarding import _audit_case, get_case
from frostline.onboarding_common import SUBMIT_OK, document_rows, live_case
from frostline.onboarding_schema import require_onboarding_schema
from frostline.timeutil import now_ts

if TYPE_CHECKING:
    from typing_extensions import Unpack


def submit_case(
    conn: sqlite3.Connection, number: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Submit a draft case for review once required paper is in hand."""
    require_onboarding_schema(conn)
    with transaction(conn):
        case = live_case(conn, number)
        if case["status"] != "draft":
            raise StateError(f"case {case['number']} is {case['status']}; only draft submits")
        documents = document_rows(conn, int(case["id"]))
        missing = [
            str(doc["item_code"])
            for doc in documents
            if doc["required"] and doc["status"] not in SUBMIT_OK
        ]
        if missing:
            raise StateError(
                f"case {case['number']} cannot be submitted; required documents "
                f"outstanding: {', '.join(sorted(missing))}"
            )
        stamp = now_ts()
        conn.execute(
            "UPDATE onboarding_cases SET status = 'in_review', submitted_at = ?, "
            "updated_at = ? WHERE id = ?",
            (stamp, stamp, int(case["id"])),
        )
        _audit_case(conn, actor, "submit", case["number"], {})
    return get_case(conn, number)


def approve_case(
    conn: sqlite3.Connection, number: str, **kwargs: Unpack[ReviewKwargs]
) -> dict[str, Any]:
    """Approve an in-review case; stamps the periodic review date."""
    with _case_decision(
        conn,
        number,
        kwargs.get("on_date"),
        status="in_review",
        refusal="only in_review approves",
        require_risk=True,
    ) as (case, next_review, stamp):
        conn.execute(
            "UPDATE onboarding_cases SET status = 'approved', decided_at = ?, "
            "approved_at = ?, next_review_at = ?, updated_at = ? WHERE id = ?",
            (stamp, stamp, next_review, stamp, int(case["id"])),
        )
        _audit_case(
            conn,
            kwargs.get("actor"),
            "approve",
            case["number"],
            {"risk_rating": case["risk_rating"], "next_review_at": next_review},
        )
    return get_case(conn, number)


def reject_case(
    conn: sqlite3.Connection, number: str, **kwargs: Unpack[ReasonKwargs]
) -> dict[str, Any]:
    """Reject a draft or in-review case; terminal, frees the customer."""
    with _reason_decision(
        conn,
        number,
        kwargs["reason"],
        field="decision reason",
        allowed=("draft", "in_review"),
        refusal="only draft or in_review can be rejected (suspend an approved case instead)",
    ) as (case, cleaned_reason, stamp):
        conn.execute(
            "UPDATE onboarding_cases SET status = 'rejected', decided_at = ?, "
            "decision_reason = ?, updated_at = ? WHERE id = ?",
            (stamp, cleaned_reason, stamp, int(case["id"])),
        )
        _audit_case(conn, kwargs.get("actor"), "reject", case["number"], {"reason": cleaned_reason})
    return get_case(conn, number)


def suspend_case(
    conn: sqlite3.Connection, number: str, **kwargs: Unpack[ReasonKwargs]
) -> dict[str, Any]:
    """Suspend an approved case (cover lapsed, investigation, ...)."""
    with _reason_decision(
        conn,
        number,
        kwargs["reason"],
        field="suspension reason",
        allowed=("approved",),
        refusal="only approved suspends",
    ) as (case, cleaned_reason, stamp):
        conn.execute(
            "UPDATE onboarding_cases SET status = 'suspended', suspended_at = ?, "
            "suspension_reason = ?, updated_at = ? WHERE id = ?",
            (stamp, cleaned_reason, stamp, int(case["id"])),
        )
        _audit_case(
            conn, kwargs.get("actor"), "suspend", case["number"], {"reason": cleaned_reason}
        )
    return get_case(conn, number)


def reinstate_case(
    conn: sqlite3.Connection, number: str, **kwargs: Unpack[ReviewKwargs]
) -> dict[str, Any]:
    """Reinstate a suspended case once its paper is current again."""
    with _case_decision(
        conn, number, kwargs.get("on_date"), status="suspended", refusal="only suspended reinstates"
    ) as (case, next_review, stamp):
        conn.execute(
            "UPDATE onboarding_cases SET status = 'approved', suspended_at = '', "
            "suspension_reason = '', next_review_at = ?, updated_at = ? WHERE id = ?",
            (next_review, stamp, int(case["id"])),
        )
        _audit_case(
            conn, kwargs.get("actor"), "reinstate", case["number"], {"next_review_at": next_review}
        )
    return get_case(conn, number)


def complete_review(
    conn: sqlite3.Connection, number: str, **kwargs: Unpack[ReviewKwargs]
) -> dict[str, Any]:
    """Complete the periodic review of an approved case.

    Refused while a required document is expired — renew it first —
    so a review stamp always means the paper was current that day.
    """
    with _case_decision(
        conn,
        number,
        kwargs.get("on_date"),
        status="approved",
        refusal="only approved cases have periodic reviews",
    ) as (case, next_review, stamp):
        conn.execute(
            "UPDATE onboarding_cases SET last_reviewed_at = ?, next_review_at = ?, "
            "updated_at = ? WHERE id = ?",
            (stamp, next_review, stamp, int(case["id"])),
        )
        _audit_case(
            conn, kwargs.get("actor"), "review", case["number"], {"next_review_at": next_review}
        )
    return get_case(conn, number)


# Decision gates live in ``onboarding_decision_gates`` (split for
# size); re-exported here so callers keep one decisions module.
from frostline.onboarding_decision_gates import (  # noqa: E402,F401
    ReasonKwargs,
    ReviewKwargs,
    _approvable_next_review,
    _case_decision,
    _reason_decision,
    _ReasonRequired,
)
