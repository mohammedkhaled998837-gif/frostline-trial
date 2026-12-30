"""ABC classification, due judgement, and schedule generation.

Split from :mod:`frostline.count_policies` (policy lifecycle);
``count_policies`` re-exports these functions so callers have one
import surface. Velocity is gross movement units touching a
location (or a product's lots) inside the policy window, excluding
``count`` adjustments so yesterday's variance cannot promote a
location into a faster class.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import audit, db
from frostline.count_policies import _policy_row, resolve_policy
from frostline.count_policies_schema import require_count_policies_schema
from frostline.count_policies_terms import (
    MAX_FREQUENCY_DAYS,
    SCHEDULE_STATUSES,
    _as_of,
    _due_sort_key,
)
from frostline.errors import NotFoundError, StateError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts, parse_date
from frostline.validation import capped_limit, require_choice, require_int_range, where_clause

_audit_item = audit.entity_recorder("count_schedule_item", "count_schedule")

__all__ = [
    "cancel_schedule_item",
    "classify_locations",
    "classify_products",
    "due_locations",
    "generate_schedule",
    "list_schedule",
    "location_rows",
]


def due_locations(
    conn: sqlite3.Connection,
    *,
    policy_code: str | None = None,
    as_of: str | date | None = None,
    horizon_days: int = 0,
) -> list[dict[str, Any]]:
    """Locations due on or before ``as_of + horizon_days``, worst first.

    Never-counted locations lead, then the most overdue, then the
    fastest movers: the order a counting crew should work in.
    """
    policy = resolve_policy(conn, policy_code)
    horizon = require_int_range(
        horizon_days, field="horizon days", minimum=0, maximum=MAX_FREQUENCY_DAYS
    )
    day = _as_of(as_of)
    cutoff = _plus_days(day, horizon)
    due = [
        item
        for item in location_rows(conn, policy, day)
        if not item["due_beyond_calendar"]
        and parse_date(str(item["due_date"]), field="due date") <= cutoff
    ]
    due.sort(key=_due_sort_key)
    return due


def list_schedule(
    conn: sqlite3.Connection,
    *,
    policy_code: str | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_count_policies_schema(conn)
    capped = capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    if policy_code is not None:
        clauses.append("items.policy_id = ?")
        params.append(int(_policy_row(conn, policy_code)["id"]))
    if status is not None:
        clauses.append("items.status = ?")
        params.append(require_choice(status, SCHEDULE_STATUSES, field="status"))
    where = where_clause(clauses)
    params.append(capped)
    rows = conn.execute(
        "SELECT items.*, policies.code AS policy_code, "  # noqa: S608
        "locations.code AS location_code, chambers.code AS chamber_code "
        "FROM count_schedule_items AS items "
        "JOIN count_policies AS policies ON policies.id = items.policy_id "
        "JOIN locations ON locations.id = items.location_id "
        "JOIN chambers ON chambers.id = locations.chamber_id "
        f"{where} ORDER BY items.due_date, locations.code LIMIT ?",
        params,
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def cancel_schedule_item(
    conn: sqlite3.Connection, item_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Cancel one open schedule item; the location may be rescheduled."""
    require_count_policies_schema(conn)
    clean_id = require_int_range(item_id, field="schedule item id", minimum=1, maximum=10**18)
    with db.transaction(conn):
        row = conn.execute(
            "SELECT items.*, locations.code AS location_code "
            "FROM count_schedule_items AS items "
            "JOIN locations ON locations.id = items.location_id WHERE items.id = ?",
            (clean_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError("count schedule item", clean_id)
        if str(row["status"]) not in ("scheduled", "task_created"):
            raise StateError(f"schedule item {clean_id} is {row['status']} and cannot be cancelled")
        conn.execute(
            "UPDATE count_schedule_items SET status = 'cancelled', updated_at = ? "
            "WHERE id = ? AND status IN ('scheduled', 'task_created')",
            (now_ts(), clean_id),
        )
        _audit_item(conn, actor, "cancel", clean_id, {"location": row["location_code"]})
        updated = conn.execute(
            "SELECT * FROM count_schedule_items WHERE id = ?", (clean_id,)
        ).fetchone()
    return row_to_dict(updated)


# ABC classification and schedule generation live in sibling modules;
# re-exported here so ``count_policies_schedule`` remains the one
# import surface.
from frostline.count_policies_classify import (  # noqa: E402
    classify_locations,
    classify_products,
    location_rows,
)
from frostline.count_policies_schedule_generation import _audit_policy as _audit_policy  # noqa: E402, PLC0414
from frostline.count_policies_schedule_generation import _plus_days as _plus_days  # noqa: E402, PLC0414
from frostline.count_policies_schedule_generation import generate_schedule  # noqa: E402
