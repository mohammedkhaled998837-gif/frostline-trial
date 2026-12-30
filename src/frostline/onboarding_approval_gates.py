"""Approval gates for onboarding cases.

Split from :mod:`frostline.onboarding_common`: the document states
that satisfy submit and approval, plus the expiry, review-date, and
approvability checks that approval, reinstatement, review, and the
compliance flag all consult so they can never drift apart.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from frostline.errors import StateError, ValidationError
from frostline.timeutil import format_date
from frostline.validation import require_date

# Document states that satisfy a required item at each gate. Submit
# only needs the paper in hand; approval needs it checked.
SUBMIT_OK = ("received", "verified", "waived")
APPROVE_OK = ("verified", "waived")


def expired_required(documents: list[sqlite3.Row], as_of: date) -> list[str]:
    """Item codes of verified required documents expired by ``as_of``."""
    return [
        str(doc["item_code"])
        for doc in documents
        if doc["required"]
        and doc["status"] == "verified"
        and doc["expires_at"]
        and require_date(doc["expires_at"], field="expires_at") < as_of
    ]


def next_review_date(documents: list[sqlite3.Row], *, interval_days: int, on: date) -> str:
    """Review date: interval from ``on``, or first required expiry if sooner."""
    try:
        due = on + timedelta(days=interval_days)
    except OverflowError:
        raise ValidationError("next review date is beyond the calendar") from None
    for doc in documents:
        if doc["required"] and doc["status"] == "verified" and doc["expires_at"]:
            expiry = require_date(doc["expires_at"], field="expires_at")
            if on <= expiry < due:
                due = expiry
    return format_date(due)


def require_approvable(documents: list[sqlite3.Row], *, on: date, case_number: str) -> None:
    """Refuse approval/reinstatement while required paper is missing or stale."""
    outstanding = [
        str(doc["item_code"])
        for doc in documents
        if doc["required"] and doc["status"] not in APPROVE_OK
    ]
    if outstanding:
        raise StateError(
            f"case {case_number} cannot be approved; required documents "
            f"not verified: {', '.join(sorted(outstanding))}"
        )
    unissued = [
        str(doc["item_code"])
        for doc in documents
        if doc["required"]
        and doc["status"] == "verified"
        and doc["issued_at"]
        and require_date(doc["issued_at"], field="issued_at") > on
    ]
    if unissued:
        raise StateError(
            f"case {case_number} cannot be approved; required documents "
            f"issued after {on}: {', '.join(sorted(unissued))}"
        )
    expired = expired_required(documents, on)
    if expired:
        raise StateError(
            f"case {case_number} cannot be approved; required documents "
            f"expired: {', '.join(sorted(expired))}"
        )
