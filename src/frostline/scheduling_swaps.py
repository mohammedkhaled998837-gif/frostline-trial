"""Shift swap requests: exchanging workers on two roster entries.

A swap is filed pending and changes nothing until approved.
Approval re-judges every guard inside its write transaction — both
entries still scheduled, both workers still active, no overlap
created for either worker, and neither worker landing inside their
own approved leave — because the roster may have moved since the
request was filed.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.numbering import next_document_number
from frostline.scheduling_common import (
    CancelKwargs,
    DecisionKwargs,
    decision_texts,
    require_entry,
)
from frostline.scheduling_schema import require_scheduling_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    capped_limit,
    choice_clause,
    optional_text,
    presented_capped,
    require_positive_int,
)

if TYPE_CHECKING:
    from typing_extensions import Unpack

REQUEST_STATUSES = ("pending", "approved", "rejected", "cancelled")

__all__ = [
    "REQUEST_STATUSES",
    "approve_swap",
    "cancel_swap",
    "get_swap_request",
    "list_swap_requests",
    "reject_swap",
    "request_swap",
    "swap_record",
]


def request_swap(
    conn: sqlite3.Connection,
    entry_id: int,
    other_entry_id: int,
    *,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """File a pending request to exchange two scheduled entries."""
    require_scheduling_schema(conn)
    clean_reason = optional_text(reason, field="reason")
    if require_positive_int(entry_id, field="roster entry id") == require_positive_int(
        other_entry_id, field="other roster entry id"
    ):
        raise ValidationError("a swap needs two different roster entries")
    with db_module.transaction(conn):
        entry = require_entry(conn, entry_id)
        other = require_entry(conn, other_entry_id)
        _check_swappable(conn, entry, other)
        pending = conn.execute(
            "SELECT number FROM scheduling_swap_requests WHERE status = 'pending' "
            "AND ((entry_id = ? AND other_entry_id = ?) "
            "OR (entry_id = ? AND other_entry_id = ?)) LIMIT 1",
            (int(entry["id"]), int(other["id"]), int(other["id"]), int(entry["id"])),
        ).fetchone()
        if pending is not None:
            raise ConflictError(f"swap {pending['number']} is already pending for these entries")
        number = next_document_number(conn, prefix="SWP", table="scheduling_swap_requests")
        cursor = conn.execute(
            "INSERT INTO scheduling_swap_requests (number, entry_id, other_entry_id, "
            "status, reason, created_at) VALUES (?, ?, ?, 'pending', ?, ?)",
            (number, int(entry["id"]), int(other["id"]), clean_reason, now_ts()),
        )
        _audit_swap(
            conn,
            actor,
            "request",
            int(cursor.lastrowid or 0),
            {"number": number, "entry_id": int(entry["id"]), "other_entry_id": int(other["id"])},
        )
        return swap_record(conn, _require_swap(conn, number))


def get_swap_request(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    require_scheduling_schema(conn)
    return swap_record(conn, _require_swap(conn, number))


def list_swap_requests(
    conn: sqlite3.Connection, *, status: str | None = None, limit: int = 200
) -> list[dict[str, Any]]:
    require_scheduling_schema(conn)
    capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    choice_clause(clauses, params, "status", status, REQUEST_STATUSES, field="status")
    return presented_capped(
        conn,
        "SELECT * FROM scheduling_swap_requests",
        clauses,
        params,
        order_by="created_at, id",
        limit=limit,
        present=lambda row: swap_record(conn, row),
    )


def _decide_swap(
    conn: sqlite3.Connection,
    number: str,
    decision: str,
    kwargs: DecisionKwargs,
) -> dict[str, Any]:
    clean_by, clean_reason = decision_texts(kwargs.get("decided_by", ""), kwargs.get("reason", ""))
    actor = kwargs.get("actor")
    with db_module.transaction(conn):
        row = _require_swap(conn, number)
        if row["status"] != "pending":
            raise StateError(f"swap {row['number']} is {row['status']} and cannot be decided again")
        if decision == "approved":
            entry = require_entry(conn, int(row["entry_id"]))
            other = require_entry(conn, int(row["other_entry_id"]))
            _check_swappable(conn, entry, other)
            conn.execute(
                "UPDATE scheduling_roster_entries SET worker_id = ? WHERE id = ?",
                (int(other["worker_id"]), int(entry["id"])),
            )
            conn.execute(
                "UPDATE scheduling_roster_entries SET worker_id = ? WHERE id = ?",
                (int(entry["worker_id"]), int(other["id"])),
            )
            # Any other pending swap touching these entries was filed
            # against the workers who held them before this exchange;
            # it no longer describes the swap it asked for.
            conn.execute(
                "UPDATE scheduling_swap_requests SET status = 'cancelled', "
                "decided_at = ?, decision_reason = ? WHERE status = 'pending' "
                "AND id <> ? AND (entry_id IN (?, ?) OR other_entry_id IN (?, ?))",
                (
                    now_ts(),
                    f"superseded by swap {row['number']}",
                    int(row["id"]),
                    int(entry["id"]),
                    int(other["id"]),
                    int(entry["id"]),
                    int(other["id"]),
                ),
            )
        conn.execute(
            "UPDATE scheduling_swap_requests SET status = ?, decided_by = ?, "
            "decided_at = ?, decision_reason = ? WHERE id = ? AND status = 'pending'",
            (decision, clean_by, now_ts(), clean_reason, int(row["id"])),
        )
        _audit_swap(
            conn, actor, decision, int(row["id"]), {"number": row["number"], "decided_by": clean_by}
        )
        return swap_record(conn, _require_swap(conn, str(row["number"])))


def approve_swap(
    conn: sqlite3.Connection, number: str, **kwargs: Unpack[DecisionKwargs]
) -> dict[str, Any]:
    """Approve a swap, exchanging the workers on both entries."""
    require_scheduling_schema(conn)
    return _decide_swap(conn, number, "approved", kwargs)


def reject_swap(
    conn: sqlite3.Connection, number: str, **kwargs: Unpack[DecisionKwargs]
) -> dict[str, Any]:
    require_scheduling_schema(conn)
    return _decide_swap(conn, number, "rejected", kwargs)


def cancel_swap(
    conn: sqlite3.Connection, number: str, **kwargs: Unpack[CancelKwargs]
) -> dict[str, Any]:
    """Withdraw a pending swap request."""
    require_scheduling_schema(conn)
    return _decide_swap(conn, number, "cancelled", {**kwargs, "decided_by": ""})


# Record presentation, lookup, and guards live in a sibling module;
# re-exported here so ``scheduling_swaps`` remains the one import surface.
from frostline.scheduling_swaps_guards import _audit_swap as _audit_swap  # noqa: E402, PLC0414
from frostline.scheduling_swaps_guards import _check_swappable as _check_swappable  # noqa: E402, PLC0414
from frostline.scheduling_swaps_guards import _require_swap as _require_swap  # noqa: E402, PLC0414
from frostline.scheduling_swaps_guards import swap_record  # noqa: E402
