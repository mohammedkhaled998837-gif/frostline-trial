"""Swap record presentation, lookup, and the live swappability guards.

Split from :mod:`frostline.scheduling_swaps` (filing and deciding
swap requests); ``scheduling_swaps`` re-exports these names so
callers have one import surface. The guards are judged live at both
filing and approval time, because the roster may have moved since
the request was filed.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.scheduling_common import (
    approved_leave_covering,
    entry_record,
    overlapping_entry,
    require_entry,
)
from frostline.validation import require_date, require_text

_audit_swap = audit.entity_recorder("scheduling_swap_request", "scheduling.swap")


def swap_record(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    entry = require_entry(conn, int(row["entry_id"]))
    other = require_entry(conn, int(row["other_entry_id"]))
    return {
        "id": int(row["id"]),
        "number": row["number"],
        "status": row["status"],
        "reason": row["reason"],
        "entry": entry_record(conn, entry),
        "other_entry": entry_record(conn, other),
        "decided_by": row["decided_by"],
        "decided_at": row["decided_at"],
        "decision_reason": row["decision_reason"],
        "created_at": row["created_at"],
    }


def _require_swap(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    clean = require_text(number, field="swap number", max_length=32).upper()
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM scheduling_swap_requests WHERE number = ?", (clean,)
    ).fetchone()
    if row is None:
        raise NotFoundError("swap request", clean)
    return row


def _check_swappable(conn: sqlite3.Connection, entry: sqlite3.Row, other: sqlite3.Row) -> None:
    """Guards shared by filing and approving a swap, judged live."""
    for candidate in (entry, other):
        if candidate["status"] != "scheduled":
            raise StateError(
                f"roster entry {int(candidate['id'])} is {candidate['status']} "
                "and cannot be swapped"
            )
    if int(entry["worker_id"]) == int(other["worker_id"]):
        raise ValidationError("a swap needs two entries belonging to different workers")
    for mine, theirs in ((entry, other), (other, entry)):
        worker = conn.execute(
            "SELECT * FROM labour_workers WHERE id = ?", (int(mine["worker_id"]),)
        ).fetchone()
        if worker["status"] != "active":
            raise StateError(
                f"worker {worker['code']} is {worker['status']} and cannot take swapped shifts"
            )
        clash = overlapping_entry(
            conn,
            worker_id=int(mine["worker_id"]),
            starts_at=str(theirs["starts_at"]),
            ends_at=str(theirs["ends_at"]),
            exclude_ids=(int(entry["id"]), int(other["id"])),
        )
        if clash is not None:
            raise ConflictError(
                f"worker {worker['code']} already has roster entry {int(clash['id'])} "
                f"from {clash['starts_at']} to {clash['ends_at']} overlapping "
                f"entry {int(theirs['id'])}"
            )
        leave = approved_leave_covering(
            conn,
            worker_id=int(mine["worker_id"]),
            work_date=require_date(theirs["work_date"], field="work date"),
        )
        if leave is not None:
            raise ConflictError(
                f"worker {worker['code']} is on approved leave {leave['number']} "
                f"on {theirs['work_date']} and cannot take entry {int(theirs['id'])}"
            )
