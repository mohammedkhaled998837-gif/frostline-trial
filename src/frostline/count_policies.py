"""Cycle-count policies: ABC classes, due schedule, count tasks.

A policy turns the movement ledger into a counting programme.
Velocity is the gross movement units touching a location (or a
product's lots) inside a trailing window, excluding ``count``
adjustments themselves so yesterday's variance cannot promote a
location into a faster class. Thresholds split velocity into A/B/C;
each class carries its own count frequency, and a location falls
due when its last completed count is older than its class frequency
allows. Never-counted locations are due immediately: they are the
blind spots the programme exists to eliminate.

Exactly one policy is active at a time. Drafts can be classified
and previewed before activation, but only the active policy
generates schedule items and labour tasks. Generating is idempotent:
a location with an open count or an open schedule item is skipped
with its reason named, and an open item whose location has since
been counted is closed against that count.

Count tasks are raised through the labour domain when its tables
exist (kind ``count``, reference the location); on a database that
predates labour the schedule still works and task creation reports
``labour_available: false`` instead of failing.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.count_policies_schema import require_count_policies_schema
from frostline.count_policies_terms import (
    ABC_CLASSES,
    MAX_COUNT_MINUTES,
    MAX_FREQUENCY_DAYS,
    MAX_VELOCITY_UNITS,
    MAX_WINDOW_DAYS,
    POLICY_STATUSES,
    SCHEDULE_STATUSES,
    _clean_terms,
    _terms_values,
    abc_class,
)
from frostline.errors import ConflictError, NotFoundError, StateError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import (
    actor_name,
    capped_limit,
    optional_text,
    require_choice,
    require_code,
    require_text,
    where_clause,
)

_audit = audit.entity_recorder("count_policy", "count_policy")

__all__ = [
    "ABC_CLASSES",
    "MAX_COUNT_MINUTES",
    "MAX_FREQUENCY_DAYS",
    "MAX_VELOCITY_UNITS",
    "MAX_WINDOW_DAYS",
    "POLICY_STATUSES",
    "SCHEDULE_STATUSES",
    "abc_class",
    "activate_policy",
    "amend_policy",
    "cancel_schedule_item",
    "classify_locations",
    "classify_products",
    "create_count_tasks",
    "create_policy",
    "due_locations",
    "generate_schedule",
    "get_policy",
    "list_policies",
    "list_schedule",
    "location_rows",
    "retire_policy",
]


def _policy_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    clean = require_code(code, field="policy code")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM count_policies WHERE code = ?", (clean,)
    ).fetchone()
    if row is None:
        raise NotFoundError("count policy", clean)
    return row


def resolve_policy(conn: sqlite3.Connection, code: str | None) -> sqlite3.Row:
    """The named policy, or the active one when no code is given."""
    require_count_policies_schema(conn)
    if code is not None:
        return _policy_row(conn, code)
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM count_policies WHERE status = 'active' ORDER BY code LIMIT 1"
    ).fetchone()
    if row is None:
        raise StateError(
            "no count policy is active; create one and activate it, or name a policy explicitly"
        )
    return row


def _require_active(policy: sqlite3.Row, action: str) -> None:
    if str(policy["status"]) != "active":
        raise StateError(
            f"cannot {action} under policy {policy['code']}: it is {policy['status']}, not active"
        )


def create_policy(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    a_min_velocity_units: int,
    b_min_velocity_units: int,
    a_frequency_days: int,
    b_frequency_days: int,
    c_frequency_days: int,
    window_days: int = 90,
    tolerance_bps: int = 0,
    count_minutes: int = 30,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Create a draft policy; activate it to start scheduling."""
    require_count_policies_schema(conn)
    clean_code = require_code(code, field="policy code")
    clean_name = require_text(name, field="policy name")
    terms = _clean_terms(
        window_days=window_days,
        a_min_velocity_units=a_min_velocity_units,
        b_min_velocity_units=b_min_velocity_units,
        a_frequency_days=a_frequency_days,
        b_frequency_days=b_frequency_days,
        c_frequency_days=c_frequency_days,
        tolerance_bps=tolerance_bps,
        count_minutes=count_minutes,
    )
    clean_note = optional_text(note, field="note")
    with db.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM count_policies WHERE code = ?", (clean_code,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"count policy {clean_code} already exists")
        stamp = now_ts()
        cursor = conn.execute(
            "INSERT INTO count_policies (code, name, status, window_days, "
            "a_min_velocity_units, b_min_velocity_units, a_frequency_days, "
            "b_frequency_days, c_frequency_days, tolerance_bps, count_minutes, "
            "note, created_by, created_at, updated_at) "
            "VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean_code,
                clean_name,
                *_terms_values(terms),
                clean_note,
                actor_name(actor),
                stamp,
                stamp,
            ),
        )
        policy_id = int(cursor.lastrowid or 0)
        _audit(conn, actor, "create", policy_id, {"code": clean_code, **terms})
    return get_policy(conn, clean_code)


def get_policy(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    require_count_policies_schema(conn)
    return row_to_dict(_policy_row(conn, code))


def list_policies(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    require_count_policies_schema(conn)
    capped = capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(require_choice(status, POLICY_STATUSES, field="status"))
    where = where_clause(clauses)
    params.append(capped)
    rows = conn.execute(
        f"SELECT * FROM count_policies {where} ORDER BY code LIMIT ?",  # noqa: S608
        params,
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def amend_policy(
    conn: sqlite3.Connection,
    code: str,
    *,
    name: str | None = None,
    window_days: int | None = None,
    a_min_velocity_units: int | None = None,
    b_min_velocity_units: int | None = None,
    a_frequency_days: int | None = None,
    b_frequency_days: int | None = None,
    c_frequency_days: int | None = None,
    tolerance_bps: int | None = None,
    count_minutes: int | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Amend a draft policy; active terms are immutable history."""
    require_count_policies_schema(conn)
    with db.transaction(conn):
        policy = _policy_row(conn, code)
        if str(policy["status"]) != "draft":
            raise StateError(
                f"policy {policy['code']} is {policy['status']}; only a draft "
                "can be amended — retire it and create a successor instead"
            )
        supplied = {
            "window_days": window_days,
            "a_min_velocity_units": a_min_velocity_units,
            "b_min_velocity_units": b_min_velocity_units,
            "a_frequency_days": a_frequency_days,
            "b_frequency_days": b_frequency_days,
            "c_frequency_days": c_frequency_days,
            "tolerance_bps": tolerance_bps,
            "count_minutes": count_minutes,
        }
        merged = {
            field: (int(policy[field]) if value is None else value)
            for field, value in supplied.items()
        }
        terms = _clean_terms(**merged)
        clean_name = require_text(name, field="policy name") if name is not None else policy["name"]
        clean_note = optional_text(note, field="note") if note is not None else policy["note"]
        conn.execute(
            "UPDATE count_policies SET name = ?, window_days = ?, "
            "a_min_velocity_units = ?, b_min_velocity_units = ?, "
            "a_frequency_days = ?, b_frequency_days = ?, c_frequency_days = ?, "
            "tolerance_bps = ?, count_minutes = ?, note = ?, updated_at = ? "
            "WHERE id = ? AND status = 'draft'",
            (
                clean_name,
                *_terms_values(terms),
                clean_note,
                now_ts(),
                int(policy["id"]),
            ),
        )
        _audit(conn, actor, "amend", int(policy["id"]), {"code": policy["code"], **terms})
    return get_policy(conn, str(policy["code"]))


def activate_policy(
    conn: sqlite3.Connection, code: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Activate a draft; refused while another policy is active."""
    require_count_policies_schema(conn)
    with db.transaction(conn):
        policy = _policy_row(conn, code)
        if str(policy["status"]) != "draft":
            raise StateError(
                f"policy {policy['code']} is {policy['status']}; only a draft can be activated"
            )
        other = conn.execute(
            "SELECT code FROM count_policies WHERE status = 'active' AND id <> ?",
            (int(policy["id"]),),
        ).fetchone()
        if other is not None:
            raise ConflictError(
                f"policy {other['code']} is already active; retire it before "
                f"activating {policy['code']}"
            )
        stamp = now_ts()
        conn.execute(
            "UPDATE count_policies SET status = 'active', activated_at = ?, "
            "updated_at = ? WHERE id = ? AND status = 'draft'",
            (stamp, stamp, int(policy["id"])),
        )
        _audit(conn, actor, "activate", int(policy["id"]), {"code": policy["code"]})
    return get_policy(conn, str(policy["code"]))


def retire_policy(
    conn: sqlite3.Connection, code: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Retire a draft or active policy, cancelling its open items.

    Labour tasks already raised stay open in the labour domain: a
    dispatcher who still wants the count can run it, and the next
    policy's schedule will judge the location afresh.
    """
    require_count_policies_schema(conn)
    with db.transaction(conn):
        policy = _policy_row(conn, code)
        if str(policy["status"]) == "retired":
            raise StateError(f"policy {policy['code']} is already retired")
        stamp = now_ts()
        cancelled = conn.execute(
            "UPDATE count_schedule_items SET status = 'cancelled', updated_at = ? "
            "WHERE policy_id = ? AND status IN ('scheduled', 'task_created')",
            (stamp, int(policy["id"])),
        ).rowcount
        conn.execute(
            "UPDATE count_policies SET status = 'retired', retired_at = ?, "
            "updated_at = ? WHERE id = ?",
            (stamp, stamp, int(policy["id"])),
        )
        _audit(
            conn,
            actor,
            "retire",
            int(policy["id"]),
            {"code": policy["code"], "cancelled_items": cancelled},
        )
    result = get_policy(conn, str(policy["code"]))
    result["cancelled_items"] = cancelled
    return result


def _close_satisfied_items(conn: sqlite3.Connection, policy_id: int) -> int:
    """Close open items whose location was counted after scheduling."""
    stamp = now_ts()
    rows = conn.execute(
        "SELECT items.id AS item_id, counts.id AS count_id, "
        "counts.completed_at AS completed_at "
        "FROM count_schedule_items AS items "
        "JOIN counts ON counts.location_id = items.location_id "
        "AND counts.status = 'completed' "
        "AND counts.started_at >= items.created_at "
        "WHERE items.policy_id = ? "
        "AND items.status IN ('scheduled', 'task_created') "
        "ORDER BY counts.completed_at",
        (policy_id,),
    ).fetchall()
    closed: set[int] = set()
    for row in rows:
        item_id = int(row["item_id"])
        if item_id in closed:
            continue
        closed.add(item_id)
        conn.execute(
            "UPDATE count_schedule_items SET status = 'completed', count_id = ?, "
            "completed_at = ?, updated_at = ? WHERE id = ?",
            (int(row["count_id"]), str(row["completed_at"]), stamp, item_id),
        )
    return len(closed)


# Classification/schedule and labour tasks live in sibling modules;
# re-exported here so ``count_policies`` is the one import surface.
from frostline.count_policies_schedule import (  # noqa: E402
    cancel_schedule_item,
    classify_locations,
    classify_products,
    due_locations,
    generate_schedule,
    list_schedule,
    location_rows,
)
from frostline.count_policies_tasks import create_count_tasks  # noqa: E402
