"""Onboarding compliance flag and reports.

Split from :mod:`frostline.onboarding`; the public names are
re-exported there so callers keep one import. The expiry and review
alert reports live in ``onboarding_alert_reports`` and are
re-exported here.

The centrepiece is the ``blocked`` flag: a customer is blocked when
they have no live onboarding case, their case is not approved, a
required document is not verified or waived, or a verified required
document has expired. An overdue periodic review and documents
expiring within 30 days are warnings, not blocks — the paper is
still current, it just needs attention. The flag is surfaced for
operators and other systems; onboarding never gates order flow.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.catalog import require_customer
from frostline.onboarding_common import APPROVE_OK, document_rows, on_date
from frostline.onboarding_schema import require_onboarding_schema
from frostline.timeutil import format_date
from frostline.validation import require_date


def compliance_for_case(
    conn: sqlite3.Connection, case: sqlite3.Row | None, *, as_of: date
) -> dict[str, Any]:
    """Blocked flag and reasons for one customer's live case (or none)."""
    if case is None:
        return {
            "case_number": None,
            "case_status": None,
            "risk_rating": "",
            "blocked": True,
            "block_reasons": ["no onboarding case"],
            "warnings": [],
            "next_review_at": "",
        }
    documents = document_rows(conn, int(case["id"]))
    reasons: list[str] = []
    warnings: list[str] = []
    if case["status"] != "approved":
        reasons.append(f"case {case['number']} is {case['status']}")
    for doc in documents:
        if not doc["required"]:
            continue
        if doc["status"] not in APPROVE_OK:
            reasons.append(f"required document {doc['item_code']} is {doc['status']}")
        elif doc["status"] == "verified" and doc["expires_at"]:
            expiry = require_date(doc["expires_at"], field="expires_at")
            if expiry < as_of:
                reasons.append(f"required document {doc['item_code']} expired {expiry}")
            elif (expiry - as_of).days <= 30:
                warnings.append(f"required document {doc['item_code']} expires {expiry}")
    if case["next_review_at"] and case["status"] == "approved":
        review = require_date(case["next_review_at"], field="next_review_at")
        if review < as_of:
            warnings.append(f"periodic review overdue since {review}")
    return {
        "case_number": case["number"],
        "case_status": case["status"],
        "risk_rating": case["risk_rating"],
        "blocked": bool(reasons),
        "block_reasons": reasons,
        "warnings": warnings,
        "next_review_at": case["next_review_at"],
    }


def customer_compliance(
    conn: sqlite3.Connection, customer_code: str, *, as_of: str | None = None
) -> dict[str, Any]:
    """One customer's compliance flag; does not affect order flow."""
    require_onboarding_schema(conn)
    customer = require_customer(conn, customer_code)
    case = conn.execute(
        _CASE_SELECT + "WHERE c.customer_id = ? AND c.status <> 'rejected'",
        (int(customer["id"]),),
    ).fetchone()
    result = compliance_for_case(conn, case, as_of=on_date(as_of))
    return {
        "customer_code": customer["code"],
        "customer_name": customer["name"],
        "customer_status": customer["status"],
        **result,
    }


def compliance_report(conn: sqlite3.Connection, *, as_of: str | None = None) -> dict[str, Any]:
    """Every customer's compliance flag, blocked first, with counts.

    Closed customers are listed (their history still matters) but
    flagged ``customer_status`` so operators can ignore them; the
    blocked count covers only non-closed customers.
    """
    require_onboarding_schema(conn)
    effective = on_date(as_of)
    customers = conn.execute("SELECT * FROM customers ORDER BY code").fetchall()
    cases = {
        int(row["customer_id"]): row
        for row in conn.execute(_CASE_SELECT + "WHERE c.status <> 'rejected'").fetchall()
    }
    rows = []
    for customer in customers:
        result = compliance_for_case(conn, cases.get(int(customer["id"])), as_of=effective)
        rows.append(
            {
                "customer_code": customer["code"],
                "customer_name": customer["name"],
                "customer_status": customer["status"],
                **result,
            }
        )
    rows.sort(key=lambda row: (not row["blocked"], row["customer_code"]))
    live = [row for row in rows if row["customer_status"] != "closed"]
    return {
        "as_of": format_date(effective),
        "customer_count": len(rows),
        "blocked_count": sum(1 for row in live if row["blocked"]),
        "warning_count": sum(1 for row in live if row["warnings"]),
        "customers": rows,
    }


# The expiry and review alert reports live in
# ``onboarding_alert_reports`` (split for size); re-exported here so
# existing imports keep working. This bottom re-export is
# load-bearing and must stay after the compliance functions above:
# they resolve _CASE_SELECT from this module at call time, and
# ``frostline.onboarding`` reads document_expiry_alerts and
# review_due_report back from here.
from frostline.onboarding_alert_reports import _CASE_SELECT as _CASE_SELECT  # noqa: E402, PLC0414
from frostline.onboarding_alert_reports import _alert_window as _alert_window  # noqa: E402, PLC0414
from frostline.onboarding_alert_reports import (  # noqa: E402
    document_expiry_alerts as document_expiry_alerts,  # noqa: PLC0414
)
from frostline.onboarding_alert_reports import (  # noqa: E402
    review_due_report as review_due_report,  # noqa: PLC0414
)
