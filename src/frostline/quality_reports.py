"""Quality read models: NCR/action lists and the summary report."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.quality_common import (
    ACTION_STATUSES,
    NCR_STATUSES,
    SEVERITIES,
    fetch_all,
    fetch_one,
    resolve_chamber,
)
from frostline.quality_schema import require_quality_schema
from frostline.render import rows_to_dicts
from frostline.timeutil import format_date, parse_date, today_utc
from frostline.validation import (
    add_filter,
    capped_limit,
    choice_clause,
    require_text,
    where_clause,
)


def list_nonconformances(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    severity: str | None = None,
    chamber_code: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    require_quality_schema(conn)
    capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    choice_clause(clauses, params, "n.status", status, NCR_STATUSES, field="nonconformance status")
    choice_clause(clauses, params, "n.severity", severity, SEVERITIES, field="severity")
    add_filter(
        clauses,
        params,
        "n.chamber_id = ?",
        int(resolve_chamber(conn, chamber_code)["id"]) if chamber_code is not None else None,
    )
    where = where_clause(clauses)
    params.append(limit)
    return rows_to_dicts(
        fetch_all(
            conn,
            "SELECT n.*, ch.code AS chamber_code, "  # noqa: S608
            "(SELECT COUNT(*) FROM quality_corrective_actions a WHERE a.ncr_id = n.id "
            "AND a.status IN ('open', 'in_progress', 'awaiting_verification')) AS open_actions "
            "FROM quality_nonconformances n LEFT JOIN chambers ch ON ch.id = n.chamber_id "
            f"{where} ORDER BY n.raised_at, n.id LIMIT ?",
            tuple(params),
        )
    )


def list_corrective_actions(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    owner: str | None = None,
    overdue_as_of: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    require_quality_schema(conn)
    capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    choice_clause(clauses, params, "a.status", status, ACTION_STATUSES, field="action status")
    add_filter(
        clauses,
        params,
        "a.owner = ?",
        require_text(owner, field="action owner", max_length=80) if owner is not None else None,
    )
    if overdue_as_of is not None:
        as_of = parse_date(overdue_as_of, field="overdue as-of date")
        clauses.append(
            "a.status IN ('open', 'in_progress', 'awaiting_verification') AND a.due_date < ?"
        )
        params.append(format_date(as_of))
    where = where_clause(clauses)
    params.append(limit)
    return rows_to_dicts(
        fetch_all(
            conn,
            "SELECT a.*, n.number AS ncr_number, n.severity AS ncr_severity "  # noqa: S608
            "FROM quality_corrective_actions a "
            "JOIN quality_nonconformances n ON n.id = a.ncr_id "
            f"{where} ORDER BY a.due_date, a.id LIMIT ?",
            tuple(params),
        )
    )


def quality_summary(conn: sqlite3.Connection, *, as_of: str | None = None) -> dict[str, Any]:
    """Open NCRs by severity and age, overdue work, checklist pass rates."""
    require_quality_schema(conn)
    reference = parse_date(as_of, field="as-of date") if as_of else today_utc()
    reference_text = format_date(reference)
    open_ncrs = fetch_all(
        conn,
        "SELECT severity, raised_at FROM quality_nonconformances "
        "WHERE status IN ('open', 'contained')",
    )
    by_severity = dict.fromkeys(SEVERITIES, 0)
    age_buckets = {"0_7_days": 0, "8_30_days": 0, "over_30_days": 0}
    for ncr in open_ncrs:
        by_severity[str(ncr["severity"])] += 1
        age = (reference - parse_date(str(ncr["raised_at"])[:10])).days
        if age <= 7:
            age_buckets["0_7_days"] += 1
        elif age <= 30:
            age_buckets["8_30_days"] += 1
        else:
            age_buckets["over_30_days"] += 1
    overdue_inspections = fetch_all(
        conn,
        "SELECT n.id, n.scheduled_for, n.status, c.code AS checklist_code, "
        "ch.code AS chamber_code, n.area FROM quality_inspections n "
        "JOIN quality_checklists c ON c.id = n.checklist_id "
        "LEFT JOIN chambers ch ON ch.id = n.chamber_id "
        "WHERE n.status IN ('scheduled', 'in_progress') AND n.scheduled_for < ? "
        "ORDER BY n.scheduled_for, n.id",
        (reference_text,),
    )
    overdue_actions = fetch_all(
        conn,
        "SELECT a.id, a.title, a.owner, a.due_date, a.status, n.number AS ncr_number "
        "FROM quality_corrective_actions a "
        "JOIN quality_nonconformances n ON n.id = a.ncr_id "
        "WHERE a.status IN ('open', 'in_progress', 'awaiting_verification') "
        "AND a.due_date < ? ORDER BY a.due_date, a.id",
        (reference_text,),
    )
    pass_rates = fetch_all(
        conn,
        "SELECT c.code AS checklist_code, "
        "SUM(CASE WHEN n.result = 'pass' THEN 1 ELSE 0 END) AS passed, "
        "SUM(CASE WHEN n.result = 'fail' THEN 1 ELSE 0 END) AS failed, "
        "COUNT(n.id) AS completed FROM quality_checklists c "
        "LEFT JOIN quality_inspections n ON n.checklist_id = c.id AND n.status = 'completed' "
        "GROUP BY c.id ORDER BY c.code",
    )
    rates: list[dict[str, Any]] = []
    for row in pass_rates:
        completed = int(row["completed"])
        passed = int(row["passed"] or 0)
        rates.append(
            {
                "checklist_code": str(row["checklist_code"]),
                "completed": completed,
                "passed": passed,
                "failed": int(row["failed"] or 0),
                "pass_rate_percent": round(100.0 * passed / completed, 1) if completed else None,
            }
        )
    item_outcomes = fetch_one(
        conn,
        "SELECT SUM(outcome = 'pass') AS passed, SUM(outcome = 'fail') AS failed, "
        "SUM(outcome = 'na') AS na FROM quality_inspection_results",
    )
    return {
        "as_of": reference_text,
        "open_nonconformances": len(open_ncrs),
        "open_by_severity": by_severity,
        "open_by_age": age_buckets,
        "overdue_inspections": rows_to_dicts(overdue_inspections),
        "overdue_actions": rows_to_dicts(overdue_actions),
        "checklist_pass_rates": rates,
        "item_outcomes": {
            "pass": int(item_outcomes["passed"] or 0) if item_outcomes else 0,
            "fail": int(item_outcomes["failed"] or 0) if item_outcomes else 0,
            "na": int(item_outcomes["na"] or 0) if item_outcomes else 0,
        },
    }
