"""Listings and recovery reporting for insurance claims.

Recovery is reported the way an operator reconciles it: what was
claimed, what the deductible and limit left approvable, what was
approved, and what actually arrived. Rates are exact basis points
(floored) of payout over claimed, ``None`` when nothing was claimed
yet, so a draft with no lines never reads as zero recovery.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.claims_common import (
    CLAIM_STATUSES,
    COVERAGE_KINDS,
    POLICY_STATUSES,
    _claim_dict,
    _net_claimed_cents,
    _policy_dict,
    _policy_row,
    require_str,
)
from frostline.claims_schema import require_claims_schema
from frostline.timeutil import format_date, parse_date
from frostline.validation import capped_limit, require_choice, where_clause

_CLAIM_SELECT = """
SELECT c.*, p.code AS policy_code, p.insurer AS insurer,
       p.limit_cents AS policy_limit_cents
FROM insurance_claims c
JOIN insurance_policies p ON p.id = c.policy_id
"""


def _recovery_bp(payout: int, claimed: int) -> int | None:
    return payout * 10000 // claimed if claimed > 0 else None


def list_policies(
    conn: sqlite3.Connection, *, status: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    require_claims_schema(conn)
    capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(
            require_choice(require_str(status, field="status"), POLICY_STATUSES, field="status")
        )
    where = where_clause(clauses)
    params.append(limit)
    rows = conn.execute(
        f"SELECT * FROM insurance_policies {where} ORDER BY code LIMIT ?",  # noqa: S608
        params,
    ).fetchall()
    return [_policy_dict(row) for row in rows]


def list_claims(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    cause: str | None = None,
    policy_code: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Claims newest incident first, filtered as named."""
    require_claims_schema(conn)
    capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("c.status = ?")
        params.append(
            require_choice(require_str(status, field="status"), CLAIM_STATUSES, field="status")
        )
    if cause is not None:
        clauses.append("c.cause = ?")
        params.append(
            require_choice(require_str(cause, field="cause"), COVERAGE_KINDS, field="cause")
        )
    if policy_code is not None:
        clauses.append("p.code = ?")
        params.append(str(_policy_row(conn, policy_code)["code"]))
    if since is not None:
        clauses.append("substr(c.incident_start_at, 1, 10) >= ?")
        params.append(format_date(parse_date(require_str(since, field="since"), field="since")))
    if until is not None:
        clauses.append("substr(c.incident_start_at, 1, 10) <= ?")
        params.append(format_date(parse_date(require_str(until, field="until"), field="until")))
    where = where_clause(clauses)
    params.append(limit)
    rows = conn.execute(
        f"{_CLAIM_SELECT} {where} ORDER BY c.incident_start_at DESC, c.id DESC LIMIT ?",
        params,
    ).fetchall()
    return [_claim_dict(conn, row) for row in rows]


def _group_totals(
    conn: sqlite3.Connection, column: str, values: tuple[str, ...]
) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"SELECT c.{column} AS bucket, COUNT(*) AS claims, "  # noqa: S608
        "COALESCE(SUM(c.approved_cents), 0) AS approved_cents, "
        "COALESCE(SUM(c.payout_cents), 0) AS payout_cents, "
        "COALESCE(SUM((SELECT COALESCE(SUM(l.qty_units * l.unit_value_cents), 0) "
        "FROM insurance_claim_lines l WHERE l.claim_id = c.id)), 0) AS claimed_cents "
        f"FROM insurance_claims c GROUP BY c.{column}"
    ).fetchall()
    by_bucket = {str(row["bucket"]): row for row in rows}
    report: list[dict[str, Any]] = []
    for value in values:
        row = by_bucket.get(value)
        claimed = int(row["claimed_cents"]) if row is not None else 0
        payout = int(row["payout_cents"]) if row is not None else 0
        report.append(
            {
                column: value,
                "claims": int(row["claims"]) if row is not None else 0,
                "claimed_cents": claimed,
                "approved_cents": int(row["approved_cents"]) if row is not None else 0,
                "payout_cents": payout,
                "recovery_rate_bp": _recovery_bp(payout, claimed),
            }
        )
    return report


def claims_by_status(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every lifecycle status, empty ones included, with money totals."""
    require_claims_schema(conn)
    return _group_totals(conn, "status", CLAIM_STATUSES)


def claims_by_cause(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Claims grouped by spoilage cause, with money totals."""
    require_claims_schema(conn)
    return _group_totals(conn, "cause", COVERAGE_KINDS)


def recovery_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    """Portfolio recovery: claimed, net of deductible, approved, paid."""
    require_claims_schema(conn)
    rows = conn.execute(
        "SELECT c.status AS status, c.deductible_cents AS deductible_cents, "
        "c.approved_cents AS approved_cents, c.payout_cents AS payout_cents, "
        "p.limit_cents AS limit_cents, "
        "(SELECT COALESCE(SUM(l.qty_units * l.unit_value_cents), 0) "
        "FROM insurance_claim_lines l WHERE l.claim_id = c.id) AS claimed_cents "
        "FROM insurance_claims c JOIN insurance_policies p ON p.id = c.policy_id"
    ).fetchall()
    claimed = sum(int(row["claimed_cents"]) for row in rows)
    net = sum(
        _net_claimed_cents(
            int(row["claimed_cents"]), int(row["deductible_cents"]), int(row["limit_cents"])
        )
        for row in rows
        if row["status"] != "denied"
    )
    approved = sum(int(row["approved_cents"]) for row in rows)
    payout = sum(int(row["payout_cents"]) for row in rows)
    return {
        "claims": len(rows),
        "open_claims": sum(1 for row in rows if row["status"] not in ("denied", "closed")),
        "claimed_cents": claimed,
        "net_claimed_cents": net,
        "approved_cents": approved,
        "payout_cents": payout,
        "outstanding_cents": approved - payout,
        "recovery_rate_bp": _recovery_bp(payout, claimed),
    }


def policy_utilization(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Per-policy limit consumption by approvals and payouts."""
    require_claims_schema(conn)
    rows = conn.execute(
        "SELECT p.code AS policy_code, p.insurer AS insurer, "
        "p.coverage_kind AS coverage_kind, p.status AS status, "
        "p.limit_cents AS limit_cents, p.deductible_cents AS deductible_cents, "
        "COUNT(c.id) AS claims, "
        "COALESCE(SUM(c.approved_cents), 0) AS approved_cents, "
        "COALESCE(SUM(c.payout_cents), 0) AS payout_cents "
        "FROM insurance_policies p "
        "LEFT JOIN insurance_claims c ON c.policy_id = p.id "
        "GROUP BY p.id ORDER BY p.code"
    ).fetchall()
    report: list[dict[str, Any]] = []
    for row in rows:
        limit = int(row["limit_cents"])
        approved = int(row["approved_cents"])
        report.append(
            {
                "policy_code": row["policy_code"],
                "insurer": row["insurer"],
                "coverage_kind": row["coverage_kind"],
                "status": row["status"],
                "limit_cents": limit,
                "deductible_cents": int(row["deductible_cents"]),
                "claims": int(row["claims"]),
                "approved_cents": approved,
                "payout_cents": int(row["payout_cents"]),
                "remaining_limit_cents": limit - approved,
                "utilization_bp": approved * 10000 // limit,
            }
        )
    return report
