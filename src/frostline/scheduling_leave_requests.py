"""Leave requests: filing and reading time-off requests.

A request is filed pending and changes nothing on the roster; the
decision workflow (approve, reject, cancel) lives in
``scheduling_requests``, which re-exports the names here so callers
have one import. The presented record names the scheduled entries
inside the range and the worker's current balance, so an approver
sees the coverage hole before deciding.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.labour import require_worker, worker_filter
from frostline.numbering import next_document_number
from frostline.scheduling_balances import LEAVE_KINDS, leave_balance
from frostline.scheduling_common import worker_code
from frostline.scheduling_schema import require_scheduling_schema
from frostline.scheduling_swaps import REQUEST_STATUSES
from frostline.timeutil import now_ts
from frostline.validation import (
    capped_limit,
    choice_clause,
    optional_text,
    presented_capped,
    require_choice,
    require_date,
    require_int_range,
    require_text,
)

MAX_LEAVE_MINUTES = 366 * 1440

__all__ = [
    "MAX_LEAVE_MINUTES",
    "get_leave_request",
    "leave_record",
    "list_leave_requests",
    "request_leave",
]


_audit_leave = audit.entity_recorder("scheduling_leave_request", "scheduling.leave")


def leave_record(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    conflicts = conn.execute(
        "SELECT id FROM scheduling_roster_entries WHERE worker_id = ? "
        "AND status = 'scheduled' AND work_date BETWEEN ? AND ? ORDER BY starts_at",
        (int(row["worker_id"]), row["starts_on"], row["ends_on"]),
    ).fetchall()
    marked = conn.execute(
        "SELECT COUNT(*) AS n FROM scheduling_roster_entries WHERE leave_request_id = ?",
        (int(row["id"]),),
    ).fetchone()
    return {
        "id": int(row["id"]),
        "number": row["number"],
        "worker_code": worker_code(conn, int(row["worker_id"])),
        "kind": row["kind"],
        "starts_on": row["starts_on"],
        "ends_on": row["ends_on"],
        "minutes": int(row["minutes"]),
        "status": row["status"],
        "reason": row["reason"],
        "decided_by": row["decided_by"],
        "decided_at": row["decided_at"],
        "decision_reason": row["decision_reason"],
        "created_at": row["created_at"],
        "conflicting_entry_ids": [int(item["id"]) for item in conflicts],
        "entries_marked_leave": int(marked["n"]),
        "balance_minutes": leave_balance(
            conn, worker_code(conn, int(row["worker_id"])), kind=str(row["kind"])
        )["balance_minutes"],
    }


def _require_leave(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    clean = require_text(number, field="leave number", max_length=32).upper()
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM scheduling_leave_requests WHERE number = ?", (clean,)
    ).fetchone()
    if row is None:
        raise NotFoundError("leave request", clean)
    return row


def request_leave(
    conn: sqlite3.Connection,
    worker_code: str,
    *,
    kind: str,
    starts_on: str,
    ends_on: str,
    minutes: int,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """File a pending time-off request; the roster is untouched.

    The returned record names scheduled entries inside the range as
    ``conflicting_entry_ids`` so the approver sees the coverage
    hole before deciding.
    """
    require_scheduling_schema(conn)
    clean_kind = require_choice(kind, LEAVE_KINDS, field="leave kind")
    start = require_date(starts_on, field="leave start")
    end = require_date(ends_on, field="leave end")
    if end < start:
        raise ValidationError(f"leave end {end} is before its start {start}")
    clean_minutes = require_int_range(
        minutes, field="leave minutes", minimum=1, maximum=MAX_LEAVE_MINUTES
    )
    range_days = (end - start).days + 1
    if clean_minutes > range_days * 1440:
        raise ValidationError(
            f"leave minutes ({clean_minutes}) exceed the {range_days}-day "
            f"range ({range_days * 1440} minutes)"
        )
    clean_reason = optional_text(reason, field="reason")
    with db_module.transaction(conn):
        worker = require_worker(conn, worker_code)
        if worker["status"] == "left":
            raise StateError(f"worker {worker['code']} has left and cannot request leave")
        number = next_document_number(conn, prefix="LVE", table="scheduling_leave_requests")
        cursor = conn.execute(
            "INSERT INTO scheduling_leave_requests (number, worker_id, kind, starts_on, "
            "ends_on, minutes, status, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
            (
                number,
                int(worker["id"]),
                clean_kind,
                start.isoformat(),
                end.isoformat(),
                clean_minutes,
                clean_reason,
                now_ts(),
            ),
        )
        _audit_leave(
            conn,
            actor,
            "request",
            int(cursor.lastrowid or 0),
            {
                "number": number,
                "worker_code": worker["code"],
                "kind": clean_kind,
                "minutes": clean_minutes,
            },
        )
        return leave_record(conn, _require_leave(conn, number))


def get_leave_request(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    require_scheduling_schema(conn)
    return leave_record(conn, _require_leave(conn, number))


def list_leave_requests(
    conn: sqlite3.Connection,
    *,
    worker_code: str | None = None,
    status: str | None = None,
    kind: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_scheduling_schema(conn)
    capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    worker_filter(conn, clauses, params, worker_code)
    choice_clause(clauses, params, "status", status, REQUEST_STATUSES, field="status")
    choice_clause(clauses, params, "kind", kind, LEAVE_KINDS, field="leave kind")
    return presented_capped(
        conn,
        "SELECT * FROM scheduling_leave_requests",
        clauses,
        params,
        order_by="starts_on, id",
        limit=limit,
        present=lambda row: leave_record(conn, row),
    )
