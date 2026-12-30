"""Document handling on onboarding cases.

Split from :mod:`frostline.onboarding` at the document seam; the
public names are re-exported there so callers keep one import.

A document walks ``pending -> received -> verified``. Recording a
copy (first submission or a renewal on an approved case) returns it
to ``received``: new paper is unverified until someone checks it,
and the compliance flag says so meanwhile. Rejection sends it back
for a corrected copy; waiver records why the requirement does not
apply to this customer. The reasoned decisions (rejection and
waiver) live in :mod:`frostline.onboarding_document_decisions` and
are re-exported here.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import transaction
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.onboarding_common import (
    clean_item,
    document_row,
    insert_document_row,
    live_case,
    touch_case,
)
from frostline.onboarding_common import on_date as effective_date
from frostline.onboarding_schema import require_onboarding_schema
from frostline.timeutil import format_date, now_ts
from frostline.validation import actor_name, optional_text, require_date


def add_document(
    conn: sqlite3.Connection,
    number: str,
    *,
    item_code: str,
    label: str,
    kind: str = "other",
    required: bool = True,
    requires_expiry: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Add an ad-hoc document to a draft or in-review case."""
    require_onboarding_schema(conn)
    item = clean_item(
        {
            "item_code": item_code,
            "label": label,
            "kind": kind,
            "required": required,
            "requires_expiry": requires_expiry,
        }
    )
    with transaction(conn):
        case = live_case(conn, number)
        if case["status"] not in ("draft", "in_review"):
            raise StateError(
                f"case {case['number']} is {case['status']}; documents can only "
                "be added while draft or in review"
            )
        if conn.execute(
            "SELECT 1 FROM onboarding_documents WHERE case_id = ? AND item_code = ?",
            (int(case["id"]), item["item_code"]),
        ).fetchone():
            raise ConflictError(f"case {case['number']} already has document {item['item_code']}")
        insert_document_row(conn, int(case["id"]), item, now_ts())
        touch_case(conn, int(case["id"]))
        detail = {"item_code": item["item_code"], "kind": item["kind"]}
        _audit(conn, actor, "add", case["number"], detail)
    return _get_case(conn, number)


def record_document(
    conn: sqlite3.Connection,
    number: str,
    item_code: str,
    *,
    reference: str = "",
    issued_at: str | None = None,
    expires_at: str | None = None,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Record a received copy of a document (or a renewal)."""
    require_onboarding_schema(conn)
    cleaned_reference = optional_text(reference, field="reference", max_length=120)
    cleaned_note = optional_text(note, field="note")
    issued = require_date(issued_at, field="issued_at") if issued_at is not None else None
    expires = require_date(expires_at, field="expires_at") if expires_at is not None else None
    if issued is not None and expires is not None and expires < issued:
        raise ValidationError(f"expires_at {expires} is before issued_at {issued}")
    with transaction(conn):
        case = live_case(conn, number)
        doc = document_row(conn, int(case["id"]), item_code)
        conn.execute(
            "UPDATE onboarding_documents SET status = 'received', reference = ?, "
            "issued_at = ?, expires_at = ?, verified_at = '', verified_by = '', "
            "rejection_reason = '', waiver_reason = '', note = ?, updated_at = ? "
            "WHERE id = ?",
            (
                cleaned_reference,
                format_date(issued) if issued else "",
                format_date(expires) if expires else "",
                cleaned_note,
                now_ts(),
                int(doc["id"]),
            ),
        )
        touch_case(conn, int(case["id"]))
        _audit(
            conn,
            actor,
            "record",
            case["number"],
            {
                "item_code": doc["item_code"],
                "reference": cleaned_reference,
                "expires_at": format_date(expires) if expires else "",
            },
        )
    return _get_case(conn, number)


def verify_document(
    conn: sqlite3.Connection,
    number: str,
    item_code: str,
    *,
    on_date: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Verify a received document: dates sane, expiry present and live."""
    require_onboarding_schema(conn)
    on = effective_date(on_date)
    with transaction(conn):
        case = live_case(conn, number)
        doc = document_row(conn, int(case["id"]), item_code)
        if doc["status"] != "received":
            raise StateError(
                f"document {doc['item_code']} on case {case['number']} is "
                f"{doc['status']}; only a received document can be verified"
            )
        if doc["requires_expiry"] and not doc["expires_at"]:
            raise ValidationError(
                f"document {doc['item_code']} requires an expiry date before verification"
            )
        if doc["issued_at"] and require_date(doc["issued_at"], field="issued_at") > on:
            raise ValidationError(
                f"document {doc['item_code']} was issued {doc['issued_at']}, after {on}"
            )
        if doc["expires_at"] and require_date(doc["expires_at"], field="expires_at") < on:
            raise ValidationError(
                f"document {doc['item_code']} expired {doc['expires_at']}; "
                "record a current copy instead"
            )
        conn.execute(
            "UPDATE onboarding_documents SET status = 'verified', verified_at = ?, "
            "verified_by = ?, updated_at = ? WHERE id = ?",
            (now_ts(), actor_name(actor), now_ts(), int(doc["id"])),
        )
        touch_case(conn, int(case["id"]))
        _audit(conn, actor, "verify", case["number"], {"item_code": doc["item_code"]})
    return _get_case(conn, number)


# Rejection/waiver live in ``onboarding_document_decisions`` (split
# for size); re-exported here so callers see one documents module.
# ``_audit`` and ``_get_case`` above resolve through this import at
# call time, so it must stay at module level in this file.
from frostline.onboarding_document_decisions import (  # noqa: E402,F401
    _audit,
    _document_decision,
    _get_case,
    reject_document,
    waive_document,
)
