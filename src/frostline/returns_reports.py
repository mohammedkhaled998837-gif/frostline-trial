"""Return reports: open-RMA aging and disposition summary.

Aging buckets open authorizations (authorized, received, inspected)
by whole days since authorization, so a return the customer promised
but never shipped, and units received but never inspected, both stay
visible instead of ageing silently in quarantine. The disposition
summary covers RMAs closed in a period: units by disposition and the
suggested credit those closures produced.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.errors import ValidationError
from frostline.money import format_cents
from frostline.returns_schema import require_returns_schema
from frostline.timeutil import days_between, format_date, parse_date, today_utc
from frostline.validation import require_code

_AGING_BUCKETS = ("days_0_7", "days_8_30", "days_31_90", "days_90_plus")


def _bucket(age_days: int) -> str:
    if age_days <= 7:
        return "days_0_7"
    if age_days <= 30:
        return "days_8_30"
    if age_days <= 90:
        return "days_31_90"
    return "days_90_plus"


def open_returns_aging(
    conn: sqlite3.Connection,
    *,
    as_of: str | date | None = None,
    customer_code: str | None = None,
) -> dict[str, Any]:
    """Open RMAs with age, outstanding units, and inspection backlog."""
    require_returns_schema(conn)
    reference = (
        parse_date(as_of, field="as_of") if isinstance(as_of, str) else (as_of or today_utc())
    )
    clauses = ["r.status IN ('authorized', 'received', 'inspected')"]
    params: list[object] = []
    if customer_code is not None:
        clauses.append("c.code = ?")
        params.append(require_code(customer_code, field="customer code"))
    rows = conn.execute(
        "SELECT r.number, r.status, r.authorized_at, c.code AS customer_code, "  # noqa: S608
        "COALESCE(SUM(rl.expected_qty), 0) AS expected_qty, "
        "COALESCE(SUM(rl.received_qty), 0) AS received_qty, "
        "COALESCE(SUM(rl.received_qty - rl.restocked_qty - rl.quarantined_qty "
        "- rl.disposed_qty), 0) AS awaiting_inspection_qty "
        "FROM return_authorizations r JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN return_lines rl ON rl.return_id = r.id "
        f"WHERE {' AND '.join(clauses)} "
        "GROUP BY r.id ORDER BY r.authorized_at, r.number",
        params,
    ).fetchall()
    buckets = dict.fromkeys(_AGING_BUCKETS, 0)
    open_rows: list[dict[str, Any]] = []
    for row in rows:
        authorized = parse_date(str(row["authorized_at"])[:10], field="authorized_at")
        age = max(0, days_between(authorized, reference))
        bucket = _bucket(age)
        buckets[bucket] += 1
        open_rows.append(
            {
                "number": str(row["number"]),
                "customer_code": str(row["customer_code"]),
                "status": str(row["status"]),
                "authorized_at": str(row["authorized_at"]),
                "age_days": age,
                "bucket": bucket,
                "expected_qty": int(row["expected_qty"]),
                "received_qty": int(row["received_qty"]),
                "outstanding_qty": int(row["expected_qty"]) - int(row["received_qty"]),
                "awaiting_inspection_qty": int(row["awaiting_inspection_qty"]),
            }
        )
    return {
        "as_of": format_date(reference),
        "open_count": len(open_rows),
        "buckets": buckets,
        "awaiting_inspection_qty": sum(r["awaiting_inspection_qty"] for r in open_rows),
        "outstanding_qty": sum(r["outstanding_qty"] for r in open_rows),
        "returns": open_rows,
    }


def disposition_summary(
    conn: sqlite3.Connection,
    *,
    start: str | date,
    end: str | date,
    customer_code: str | None = None,
) -> dict[str, Any]:
    """Units by disposition and suggested credit for RMAs closed in period.

    The period is inclusive calendar dates judged on ``closed_at``;
    RMAs still open are reported by :func:`open_returns_aging`, not
    half-counted here.
    """
    require_returns_schema(conn)
    first = parse_date(start, field="start") if isinstance(start, str) else start
    last = parse_date(end, field="end") if isinstance(end, str) else end
    if last < first:
        raise ValidationError(f"end {format_date(last)} is before start {format_date(first)}")
    clauses = [
        "r.status = 'closed'",
        "substr(r.closed_at, 1, 10) >= ?",
        "substr(r.closed_at, 1, 10) <= ?",
    ]
    params: list[object] = [format_date(first), format_date(last)]
    if customer_code is not None:
        clauses.append("c.code = ?")
        params.append(require_code(customer_code, field="customer code"))
    where = " AND ".join(clauses)
    totals = conn.execute(
        "SELECT COUNT(DISTINCT r.id) AS closed_count, "  # noqa: S608
        "COALESCE(SUM(rl.expected_qty), 0) AS expected_qty, "
        "COALESCE(SUM(rl.received_qty), 0) AS received_qty, "
        "COALESCE(SUM(rl.restocked_qty), 0) AS restocked_qty, "
        "COALESCE(SUM(rl.quarantined_qty), 0) AS quarantined_qty, "
        "COALESCE(SUM(rl.disposed_qty), 0) AS disposed_qty, "
        "COALESCE(SUM(rl.restocked_qty * rl.unit_value_cents), 0) "
        "AS restocked_value_cents "
        "FROM return_authorizations r JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN return_lines rl ON rl.return_id = r.id "
        f"WHERE {where}",
        params,
    ).fetchone()
    credit = conn.execute(
        "SELECT COALESCE(SUM(r.suggested_credit_cents), 0) AS credit, "  # noqa: S608
        "SUM(CASE WHEN r.credit_note_number != '' THEN 1 ELSE 0 END) AS with_note "
        "FROM return_authorizations r JOIN customers c ON c.id = r.customer_id "
        f"WHERE {where}",
        params,
    ).fetchone()
    by_customer = conn.execute(
        "SELECT c.code AS customer_code, COUNT(DISTINCT r.id) AS closed_count, "  # noqa: S608
        "COALESCE(SUM(rl.restocked_qty), 0) AS restocked_qty, "
        "COALESCE(SUM(rl.quarantined_qty), 0) AS quarantined_qty, "
        "COALESCE(SUM(rl.disposed_qty), 0) AS disposed_qty "
        "FROM return_authorizations r JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN return_lines rl ON rl.return_id = r.id "
        f"WHERE {where} GROUP BY c.code ORDER BY c.code",
        params,
    ).fetchall()
    suggested = int(credit["credit"])
    return {
        "period_start": format_date(first),
        "period_end": format_date(last),
        "closed_count": int(totals["closed_count"]),
        "expected_qty": int(totals["expected_qty"]),
        "received_qty": int(totals["received_qty"]),
        "never_arrived_qty": int(totals["expected_qty"]) - int(totals["received_qty"]),
        "restocked_qty": int(totals["restocked_qty"]),
        "quarantined_qty": int(totals["quarantined_qty"]),
        "disposed_qty": int(totals["disposed_qty"]),
        "restocked_value_cents": int(totals["restocked_value_cents"]),
        "suggested_credit_cents": suggested,
        "suggested_credit_display": format_cents(suggested),
        "with_credit_note_count": int(credit["with_note"] or 0),
        "by_customer": [
            {
                "customer_code": str(row["customer_code"]),
                "closed_count": int(row["closed_count"]),
                "restocked_qty": int(row["restocked_qty"]),
                "quarantined_qty": int(row["quarantined_qty"]),
                "disposed_qty": int(row["disposed_qty"]),
            }
            for row in by_customer
        ],
    }
