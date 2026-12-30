"""Customer onboarding cases and compliance documents.

Before a customer stores food with the warehouse, someone checks who
they are: a trade licence, insurance that covers the goods, a
food-safety certificate, a tax id. This module runs that check as a
case with a paper trail instead of a folder on a desk.

A checklist template (see :mod:`frostline.onboarding_templates`)
names the documents a class of customer must produce. Opening a case
snapshots the template's items into document rows, so retiring or
replacing a template never rewrites a case in flight. Documents are
recorded and verified (see :mod:`frostline.onboarding_documents`).
The case itself walks ``draft -> in_review -> approved``; approval
requires every required document verified (or waived) and unexpired,
plus a risk rating, and stamps the next periodic review date — the
earlier of the template's review interval and the first required
document expiry, so the review lands before cover lapses.

An approved case is the customer's standing compliance record. It
can be suspended and reinstated, its documents can be renewed in
place, and completing a periodic review pushes the review date
forward. A rejected case is terminal and frees the customer to open
a fresh one; there is at most one live case per customer.

Onboarding deliberately does not gate order flow. It surfaces a
``blocked`` flag with reasons (see
:func:`frostline.onboarding_reports.customer_compliance`) for
operators and other systems to act on.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import transaction
from frostline.onboarding_common import (
    CASE_STATUSES,
    DOCUMENT_KINDS,
    DOCUMENT_STATUSES,
    RISK_RATINGS,
    TEMPLATE_STATUSES,
    live_case,
    present_case,
)
from frostline.onboarding_schema import require_onboarding_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    pagination_params,
    require_choice,
    require_code,
    where_clause,
)

# -- cases -------------------------------------------------------------


def list_cases(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    customer_code: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    require_onboarding_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("c.status = ?")
        params.append(require_choice(status, CASE_STATUSES, field="case status"))
    if customer_code is not None:
        clauses.append("cu.code = ?")
        params.append(require_code(customer_code, field="customer code"))
    query = (
        "SELECT c.*, cu.code AS customer_code, cu.name AS customer_name, "  # noqa: S608
        "t.code AS template_code, t.review_interval_days "
        "FROM onboarding_cases c "
        "JOIN customers cu ON cu.id = c.customer_id "
        "JOIN onboarding_templates t ON t.id = c.template_id "
        f"{where_clause(clauses)} ORDER BY c.number LIMIT ? OFFSET ?"
    )
    rows = conn.execute(
        query,
        (*params, *pagination_params(limit, offset)),
    ).fetchall()
    return [present_case(conn, row) for row in rows]


def set_risk_rating(
    conn: sqlite3.Connection, number: str, *, risk_rating: str, actor: str | None = None
) -> dict[str, Any]:
    require_onboarding_schema(conn)
    cleaned = require_choice(risk_rating, RISK_RATINGS, field="risk rating")
    with transaction(conn):
        row = live_case(conn, number)
        conn.execute(
            "UPDATE onboarding_cases SET risk_rating = ?, updated_at = ? WHERE id = ?",
            (cleaned, now_ts(), int(row["id"])),
        )
        _audit_case(conn, actor, "risk", row["number"], {"risk_rating": cleaned})
    return get_case(conn, number)


# Case opening, decisions, templates, documents, and reports live
# in their own modules and are re-exported here so callers keep one
# import. set_risk_rating above reads _audit_case and get_case back
# from this namespace at call time, and the decisions module imports
# both from here, so the cases import must stay first.
from frostline.onboarding_cases import _audit_case as _audit_case  # noqa: E402, PLC0414
from frostline.onboarding_cases import (  # noqa: E402
    get_case,
    open_case,
)
from frostline.onboarding_decisions import (  # noqa: E402
    approve_case,
    complete_review,
    reinstate_case,
    reject_case,
    submit_case,
    suspend_case,
)
from frostline.onboarding_document_decisions import (  # noqa: E402
    reject_document,
    waive_document,
)
from frostline.onboarding_documents import (  # noqa: E402
    add_document,
    record_document,
    verify_document,
)
from frostline.onboarding_reports import (  # noqa: E402
    compliance_for_case,
    compliance_report,
    customer_compliance,
    document_expiry_alerts,
    review_due_report,
)
from frostline.onboarding_templates import (  # noqa: E402
    create_template,
    get_template,
    list_templates,
    set_template_status,
)

__all__ = [
    "CASE_STATUSES",
    "DOCUMENT_KINDS",
    "DOCUMENT_STATUSES",
    "RISK_RATINGS",
    "TEMPLATE_STATUSES",
    "add_document",
    "approve_case",
    "complete_review",
    "compliance_for_case",
    "compliance_report",
    "create_template",
    "customer_compliance",
    "document_expiry_alerts",
    "get_case",
    "get_template",
    "list_cases",
    "list_templates",
    "open_case",
    "record_document",
    "reinstate_case",
    "reject_case",
    "reject_document",
    "review_due_report",
    "set_risk_rating",
    "set_template_status",
    "submit_case",
    "suspend_case",
    "verify_document",
    "waive_document",
]
