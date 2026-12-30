"""Onboarding case opening and lookup.

Split from :mod:`frostline.onboarding`, which re-exports
:func:`open_case` and :func:`get_case` so callers keep one import.
Opening a case snapshots the template's items into document rows,
so retiring or replacing a template never rewrites a case in flight,
and there is at most one live case per customer.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.catalog import require_customer
from frostline.db import transaction
from frostline.errors import ConflictError, StateError
from frostline.numbering import next_document_number
from frostline.onboarding_common import (
    case_row,
    insert_document_row,
    present_case,
    template_row,
)
from frostline.onboarding_schema import require_onboarding_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text

_audit_case = audit.entity_recorder("onboarding_case", "onboarding.case")


def open_case(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    template_code: str,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Open an onboarding case, snapshotting the template's items.

    One live case per customer: a draft, in-review, approved, or
    suspended case must be resolved (or rejected) before another
    opens, so there is never doubt about which record governs.
    """
    require_onboarding_schema(conn)
    cleaned_note = optional_text(note, field="note")
    with transaction(conn):
        customer = require_customer(conn, customer_code)
        if customer["status"] == "closed":
            raise StateError(f"customer {customer['code']} is closed; cannot onboard")
        template = template_row(conn, template_code)
        if template["status"] != "active":
            raise StateError(f"template {template['code']} is retired; cannot open cases")
        live = conn.execute(
            "SELECT number, status FROM onboarding_cases "
            "WHERE customer_id = ? AND status <> 'rejected'",
            (int(customer["id"]),),
        ).fetchone()
        if live is not None:
            raise ConflictError(
                f"customer {customer['code']} already has live case "
                f"{live['number']} ({live['status']})"
            )
        number = next_document_number(conn, prefix="ONB", table="onboarding_cases")
        stamp = now_ts()
        cursor = conn.execute(
            "INSERT INTO onboarding_cases "
            "(number, customer_id, template_id, note, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (number, int(customer["id"]), int(template["id"]), cleaned_note, stamp, stamp),
        )
        case_id = int(cursor.lastrowid or 0)
        items = conn.execute(
            "SELECT * FROM onboarding_template_items WHERE template_id = ?",
            (int(template["id"]),),
        ).fetchall()
        for item in items:
            insert_document_row(conn, case_id, item, stamp)
        _audit_case(
            conn,
            actor,
            "open",
            number,
            {"customer": customer["code"], "template": template["code"]},
        )
    return get_case(conn, number)


def get_case(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    require_onboarding_schema(conn)
    return present_case(conn, case_row(conn, number))
