"""Decision gates for onboarding cases.

Split from :mod:`frostline.onboarding_decisions`, which re-exports
these names. Paper-gated decisions (approve, reinstate, periodic
review) and reasoned decisions (reject, suspend) each open through
one context manager here, so the status guard, the paper or reason
check, and the shared timestamp cannot drift between callers.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from datetime import date
from typing import TypedDict

from frostline.db import transaction
from frostline.errors import StateError
from frostline.onboarding_common import (
    document_rows,
    live_case,
    next_review_date,
    require_approvable,
)
from frostline.onboarding_common import on_date as effective_date
from frostline.onboarding_schema import require_onboarding_schema
from frostline.timeutil import now_ts
from frostline.validation import require_text


def _approvable_next_review(conn: sqlite3.Connection, case: sqlite3.Row, on: date) -> str:
    """Gate a decision on current paper; return its review date."""
    documents = document_rows(conn, int(case["id"]))
    require_approvable(documents, on=on, case_number=str(case["number"]))
    return next_review_date(documents, interval_days=int(case["review_interval_days"]), on=on)


@contextlib.contextmanager
def _case_decision(
    conn: sqlite3.Connection,
    number: str,
    on_date: str | None,
    *,
    status: str,
    refusal: str,
    require_risk: bool = False,
) -> Iterator[tuple[sqlite3.Row, str, str]]:
    """Open a paper-gated case decision inside its write transaction.

    Yields the live case, its next review date, and one timestamp for
    every stamp the decision writes, so approve, reinstate, and
    periodic review cannot drift on the gate they share.
    """
    require_onboarding_schema(conn)
    on = effective_date(on_date)
    with transaction(conn):
        case = live_case(conn, number)
        if case["status"] != status:
            raise StateError(f"case {case['number']} is {case['status']}; {refusal}")
        if require_risk and not case["risk_rating"]:
            raise StateError(f"case {case['number']} has no risk rating; set one first")
        yield case, _approvable_next_review(conn, case, on), now_ts()


class ReviewKwargs(TypedDict, total=False):
    on_date: str | None
    actor: str | None


class _ReasonRequired(TypedDict):
    reason: str


class ReasonKwargs(_ReasonRequired, total=False):
    actor: str | None


@contextlib.contextmanager
def _reason_decision(
    conn: sqlite3.Connection,
    number: str,
    reason: str,
    *,
    field: str,
    allowed: tuple[str, ...],
    refusal: str,
) -> Iterator[tuple[sqlite3.Row, str, str]]:
    """Open a reasoned case decision: live case, cleaned reason, stamp."""
    require_onboarding_schema(conn)
    cleaned_reason = require_text(reason, field=field)
    with transaction(conn):
        case = live_case(conn, number)
        if case["status"] not in allowed:
            raise StateError(f"case {case['number']} is {case['status']}; {refusal}")
        yield case, cleaned_reason, now_ts()
