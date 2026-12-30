"""Reasoned document decisions on onboarding cases.

Split from :mod:`frostline.onboarding_documents`, which re-exports
these names. Rejection sends a document back for a corrected copy;
waiver records why the requirement does not apply to this customer.
Both share one decision shape: a cleaned reason, a status guard, the
write, then the case touch and audit entry in the same transaction.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import StateError
from frostline.onboarding_common import case_row, document_row, live_case, present_case, touch_case
from frostline.onboarding_schema import require_onboarding_schema
from frostline.timeutil import now_ts
from frostline.validation import require_text

_audit = audit.entity_recorder("onboarding_case", "onboarding.document")


def _get_case(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    return present_case(conn, case_row(conn, number))


@contextmanager
def _document_decision(
    conn: sqlite3.Connection,
    number: str,
    item_code: str,
    reason: str,
    *,
    field: str,
    actor: str | None,
    action: str,
) -> Iterator[tuple[sqlite3.Row, sqlite3.Row, str]]:
    """Open a reasoned document decision inside its write transaction.

    The schema gate and the reason cleaning run before the
    transaction, in that order; the caller guards the document's
    status and writes its update, and the case touch and audit
    entry follow in the same transaction once that write succeeds,
    so rejection and waiver cannot drift on the shape they share.
    """
    require_onboarding_schema(conn)
    cleaned_reason = require_text(reason, field=field)
    with transaction(conn):
        case = live_case(conn, number)
        doc = document_row(conn, int(case["id"]), item_code)
        yield case, doc, cleaned_reason
        touch_case(conn, int(case["id"]))
        detail = {"item_code": doc["item_code"], "reason": cleaned_reason}
        _audit(conn, actor, action, case["number"], detail)


def reject_document(
    conn: sqlite3.Connection, number: str, item_code: str, *, reason: str, actor: str | None = None
) -> dict[str, Any]:
    """Reject a received (or previously verified) document with a reason."""
    with _document_decision(
        conn, number, item_code, reason, field="rejection reason", actor=actor, action="reject"
    ) as (case, doc, cleaned_reason):
        if doc["status"] not in ("received", "verified"):
            raise StateError(
                f"document {doc['item_code']} on case {case['number']} is "
                f"{doc['status']}; only received or verified documents can be rejected"
            )
        conn.execute(
            "UPDATE onboarding_documents SET status = 'rejected', "
            "rejection_reason = ?, verified_at = '', verified_by = '', "
            "updated_at = ? WHERE id = ?",
            (cleaned_reason, now_ts(), int(doc["id"])),
        )
    return _get_case(conn, number)


def waive_document(
    conn: sqlite3.Connection, number: str, item_code: str, *, reason: str, actor: str | None = None
) -> dict[str, Any]:
    """Waive a document requirement for this case, with a recorded reason."""
    with _document_decision(
        conn, number, item_code, reason, field="waiver reason", actor=actor, action="waive"
    ) as (case, doc, cleaned_reason):
        if doc["status"] == "verified":
            raise StateError(
                f"document {doc['item_code']} on case {case['number']} is already "
                "verified; there is nothing to waive"
            )
        conn.execute(
            "UPDATE onboarding_documents SET status = 'waived', waiver_reason = ?, "
            "rejection_reason = '', updated_at = ? WHERE id = ?",
            (cleaned_reason, now_ts(), int(doc["id"])),
        )
    return _get_case(conn, number)
