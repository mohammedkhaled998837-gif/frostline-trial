"""Scheduled inspection read views: one run, lists, and due work.

Split from ``quality_inspections`` for size; scheduling stays
there, and ``quality_inspections`` re-exports these names so
callers see one inspections module.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline.quality_common import (
    INSPECTION_STATUSES,
    fetch_all,
    fetch_one,
    get_inspection_row,
    resolve_chamber,
    resolve_checklist,
)
from frostline.quality_schema import require_quality_schema
from frostline.render import row_to_dict, rows_to_dicts
from frostline.timeutil import format_date, parse_date, today_utc
from frostline.validation import (
    add_filter,
    capped_limit,
    choice_clause,
    require_int_range,
    where_clause,
)

_INSPECTION_SELECT = (
    "SELECT n.*, c.code AS checklist_code, ch.code AS chamber_code "
    "FROM quality_inspections n JOIN quality_checklists c ON c.id = n.checklist_id "
    "LEFT JOIN chambers ch ON ch.id = n.chamber_id "
)


def get_inspection(conn: sqlite3.Connection, inspection_id: int) -> dict[str, Any]:
    require_quality_schema(conn)
    row = get_inspection_row(conn, inspection_id)
    payload = row_to_dict(row)
    checklist = fetch_one(
        conn, "SELECT code, name FROM quality_checklists WHERE id = ?", (int(row["checklist_id"]),)
    )
    payload["checklist_code"] = str(checklist["code"]) if checklist else ""
    payload["checklist_name"] = str(checklist["name"]) if checklist else ""
    chamber = (
        fetch_one(conn, "SELECT code FROM chambers WHERE id = ?", (int(row["chamber_id"]),))
        if row["chamber_id"] is not None
        else None
    )
    payload["chamber_code"] = str(chamber["code"]) if chamber else ""
    results = fetch_all(
        conn,
        "SELECT r.*, i.position, i.prompt, i.check_type, i.min_milli, i.max_milli, i.unit, "
        "i.severity_on_fail, i.required FROM quality_inspection_results r "
        "JOIN quality_checklist_items i ON i.id = r.item_id "
        "WHERE r.inspection_id = ? ORDER BY i.position",
        (inspection_id,),
    )
    items = fetch_all(
        conn,
        "SELECT * FROM quality_checklist_items WHERE checklist_id = ? ORDER BY position",
        (int(row["checklist_id"]),),
    )
    answered = {int(result["item_id"]) for result in results}
    payload["results"] = rows_to_dicts(results)
    payload["items"] = rows_to_dicts(items)
    payload["unanswered_required"] = [
        int(item["position"])
        for item in items
        if int(item["required"]) == 1 and int(item["id"]) not in answered
    ]
    return payload


def list_inspections(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    checklist_code: str | None = None,
    chamber_code: str | None = None,
    overdue_as_of: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    require_quality_schema(conn)
    capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    choice_clause(
        clauses, params, "n.status", status, INSPECTION_STATUSES, field="inspection status"
    )
    add_filter(
        clauses,
        params,
        "n.checklist_id = ?",
        int(resolve_checklist(conn, checklist_code)["id"]) if checklist_code is not None else None,
    )
    add_filter(
        clauses,
        params,
        "n.chamber_id = ?",
        int(resolve_chamber(conn, chamber_code)["id"]) if chamber_code is not None else None,
    )
    if overdue_as_of is not None:
        as_of = parse_date(overdue_as_of, field="overdue as-of date")
        clauses.append("n.status IN ('scheduled', 'in_progress') AND n.scheduled_for < ?")
        params.append(format_date(as_of))
    where = where_clause(clauses)
    params.append(limit)
    return rows_to_dicts(
        fetch_all(
            conn,
            f"{_INSPECTION_SELECT}{where} ORDER BY n.scheduled_for, n.id LIMIT ?",
            tuple(params),
        )
    )


def due_inspections(
    conn: sqlite3.Connection, *, within_days: int = 7, as_of: str | None = None
) -> list[dict[str, Any]]:
    """Open inspections due by ``as_of + within_days``, overdue flagged."""
    require_quality_schema(conn)
    require_int_range(within_days, field="within days", minimum=0, maximum=366)
    reference = parse_date(as_of, field="as-of date") if as_of else today_utc()
    horizon = reference + timedelta(days=within_days)
    rows = fetch_all(
        conn,
        f"{_INSPECTION_SELECT}WHERE n.status IN ('scheduled', 'in_progress') "
        "AND n.scheduled_for <= ? ORDER BY n.scheduled_for, n.id",
        (format_date(horizon),),
    )
    payload = rows_to_dicts(rows)
    for entry in payload:
        due = parse_date(str(entry["scheduled_for"]))
        entry["overdue"] = due < reference
        entry["days_overdue"] = max(0, (reference - due).days)
    return payload
