"""Scheduling requests: shift swaps, time off, and leave balances.

Two request workflows act on the roster, both with the same shape:
a pending request, then a decision recorded with who decided and
why. Nothing changes on the roster until a request is approved, and
approval re-judges every guard inside its write transaction — the
roster may have moved since the request was filed.

Swaps exchange the workers on two scheduled entries. Approval
refuses when either entry is no longer scheduled, either worker is
no longer active, the exchange would overlap another scheduled
entry of either worker, or either worker would land inside their
own approved leave.

Time off is requested in whole minutes over a date range (a week
of eight-hour days is 2400 minutes; the operator states the amount,
the system does not guess at part-days). Balances are a signed
ledger per worker and kind: accruals credit, approved usage
debits, adjustments correct, and cancelling approved leave reverses
its debit. A leave policy per worker and kind carries the monthly
accrual, an optional cap, and whether the balance is enforced on
approval — annual leave normally is; sick leave often is not, and
that is a policy choice recorded in data, not hard-coded. With no
policy, annual leave is enforced and other kinds are not.

Approving leave marks the worker's scheduled roster entries inside
the range as ``leave`` linked to the request; cancelling approved
leave restores exactly those entries and reverses the debit.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from frostline import db as db_module
from frostline.errors import ConflictError, StateError
from frostline.scheduling_balances import (
    LEAVE_KINDS,
    adjust_leave_balance,
    balance_minutes,
    enforced,
    leave_balance,
    leave_balances,
    ledger_entry,
    run_leave_accrual,
    set_leave_policy,
)
from frostline.scheduling_common import DecisionKwargs, decision_texts, worker_code
from frostline.scheduling_leave_requests import _require_leave, leave_record
from frostline.scheduling_schema import require_scheduling_schema
from frostline.scheduling_swaps import (
    REQUEST_STATUSES,
    approve_swap,
    cancel_swap,
    get_swap_request,
    list_swap_requests,
    reject_swap,
    request_swap,
)
from frostline.timeutil import now_ts

if TYPE_CHECKING:
    from typing_extensions import Unpack

__all__ = [
    "LEAVE_KINDS",
    "MAX_LEAVE_MINUTES",
    "REQUEST_STATUSES",
    "adjust_leave_balance",
    "approve_leave",
    "approve_swap",
    "cancel_leave",
    "cancel_swap",
    "get_leave_request",
    "get_swap_request",
    "leave_balance",
    "leave_balances",
    "list_leave_requests",
    "list_swap_requests",
    "reject_leave",
    "reject_swap",
    "request_leave",
    "request_swap",
    "run_leave_accrual",
    "set_leave_policy",
]


def _pending_leave(conn: sqlite3.Connection, number: str, verb: str) -> sqlite3.Row:
    """The leave row, refusing any decision once it is settled."""
    row = _require_leave(conn, number)
    if row["status"] != "pending":
        raise StateError(f"leave {row['number']} is {row['status']} and cannot be {verb}")
    return row


def _stamp_decision(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    decision: str,
    decided_by: str,
    reason: str,
    actor: str | None,
) -> dict[str, Any]:
    """Record a leave decision and audit it, inside the caller's txn."""
    conn.execute(
        "UPDATE scheduling_leave_requests SET status = ?, decided_by = ?, "
        "decided_at = ?, decision_reason = ? WHERE id = ? AND status = 'pending'",
        (decision, decided_by, now_ts(), reason, int(row["id"])),
    )
    _audit_leave(
        conn, actor, decision, int(row["id"]), {"number": row["number"], "decided_by": decided_by}
    )
    return leave_record(conn, _require_leave(conn, str(row["number"])))


@contextlib.contextmanager
def _leave_decision(
    conn: sqlite3.Connection, number: str, verb: str, kwargs: DecisionKwargs
) -> Iterator[tuple[sqlite3.Row, str, str, str | None]]:
    """Open a leave decision: pending row and cleaned decision texts."""
    require_scheduling_schema(conn)
    clean_by, clean_reason = decision_texts(kwargs.get("decided_by", ""), kwargs.get("reason", ""))
    with db_module.transaction(conn):
        yield _pending_leave(conn, number, verb), clean_by, clean_reason, kwargs.get("actor")


def approve_leave(
    conn: sqlite3.Connection, number: str, **kwargs: Unpack[DecisionKwargs]
) -> dict[str, Any]:
    """Approve leave: debit the balance, mark roster entries leave.

    Refused when the worker already has approved leave overlapping
    the range, or when an enforced balance cannot cover the minutes.
    """
    with _leave_decision(conn, number, "approved", kwargs) as (row, clean_by, clean_reason, actor):
        worker = conn.execute(
            "SELECT code, status FROM labour_workers WHERE id = ?", (int(row["worker_id"]),)
        ).fetchone()
        if worker is not None and worker["status"] == "left":
            raise StateError(f"worker {worker['code']} has left and cannot take leave")
        overlap = conn.execute(
            "SELECT number FROM scheduling_leave_requests WHERE worker_id = ? "
            "AND status = 'approved' AND starts_on <= ? AND ends_on >= ? LIMIT 1",
            (int(row["worker_id"]), row["ends_on"], row["starts_on"]),
        ).fetchone()
        if overlap is not None:
            raise ConflictError(
                f"worker {worker_code(conn, int(row['worker_id']))} already has "
                f"approved leave {overlap['number']} overlapping this range"
            )
        if enforced(conn, int(row["worker_id"]), str(row["kind"])):
            balance = balance_minutes(conn, int(row["worker_id"]), str(row["kind"]))
            if balance < int(row["minutes"]):
                raise ConflictError(
                    f"insufficient {row['kind']} leave balance for "
                    f"{worker_code(conn, int(row['worker_id']))}: requested "
                    f"{int(row['minutes'])} minutes, available {balance}"
                )
        ledger_entry(
            conn,
            worker_id=int(row["worker_id"]),
            kind=str(row["kind"]),
            entry_kind="usage",
            minutes=-int(row["minutes"]),
            leave_request_id=int(row["id"]),
            note=f"approved leave {row['number']}",
            actor=actor,
        )
        conn.execute(
            "UPDATE scheduling_roster_entries SET status = 'leave', leave_request_id = ? "
            "WHERE worker_id = ? AND status = 'scheduled' "
            "AND work_date BETWEEN ? AND ?",
            (int(row["id"]), int(row["worker_id"]), row["starts_on"], row["ends_on"]),
        )
        return _stamp_decision(
            conn,
            row,
            decision="approved",
            decided_by=clean_by,
            reason=clean_reason,
            actor=actor,
        )


def reject_leave(
    conn: sqlite3.Connection, number: str, **kwargs: Unpack[DecisionKwargs]
) -> dict[str, Any]:
    with _leave_decision(conn, number, "rejected", kwargs) as (row, clean_by, clean_reason, actor):
        return _stamp_decision(
            conn,
            row,
            decision="rejected",
            decided_by=clean_by,
            reason=clean_reason,
            actor=actor,
        )


# Filing and reading leave requests live in
# ``scheduling_leave_requests`` and cancelling leave in
# ``scheduling_leave_cancel`` (split for size); re-exported here so
# callers see one scheduling-requests module. The shared leave audit
# recorder travels with cancellation; the decision stamp above
# resolves it at call time.
from frostline.scheduling_leave_cancel import _audit_leave as _audit_leave  # noqa: E402, PLC0414
from frostline.scheduling_leave_cancel import cancel_leave  # noqa: E402
from frostline.scheduling_leave_requests import (  # noqa: E402
    MAX_LEAVE_MINUTES,
    get_leave_request,
    list_leave_requests,
    request_leave,
)
