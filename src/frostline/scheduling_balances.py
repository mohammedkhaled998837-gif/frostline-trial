"""Leave policies, balances, and monthly accrual.

Balances are a signed ledger in whole minutes per worker and kind —
accruals credit, approved usage debits, adjustments correct,
cancellations reverse — never a stored total that can drift from
its history. A policy carries the monthly accrual, an optional
cap, and whether the balance is enforced on approval; with no
policy, annual leave is enforced and other kinds are not. Balance
listing, adjustments, and monthly accrual live in
:mod:`frostline.scheduling_leave_balances` and are re-exported below.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.labour import require_worker
from frostline.scheduling_schema import require_scheduling_schema
from frostline.timeutil import now_ts
from frostline.validation import actor_name, require_choice, require_int_range

LEAVE_KINDS = ("annual", "sick", "unpaid", "other")
MAX_ACCRUAL_MINUTES = 366 * 1440

__all__ = [
    "LEAVE_KINDS",
    "adjust_leave_balance",
    "balance_minutes",
    "enforced",
    "leave_balance",
    "leave_balances",
    "ledger_entry",
    "run_leave_accrual",
    "set_leave_policy",
]


def _policy(conn: sqlite3.Connection, worker_id: int, kind: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM scheduling_leave_policies WHERE worker_id = ? AND kind = ?",
        (worker_id, kind),
    ).fetchone()
    return row


def balance_minutes(conn: sqlite3.Connection, worker_id: int, kind: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(minutes), 0) AS total FROM scheduling_leave_ledger "
        "WHERE worker_id = ? AND kind = ?",
        (worker_id, kind),
    ).fetchone()
    return int(row["total"])


def enforced(conn: sqlite3.Connection, worker_id: int, kind: str) -> bool:
    policy = _policy(conn, worker_id, kind)
    if policy is not None and policy["status"] == "active":
        return bool(int(policy["enforce_balance"]))
    return kind == "annual"


def ledger_entry(
    conn: sqlite3.Connection,
    *,
    worker_id: int,
    kind: str,
    entry_kind: str,
    minutes: int,
    period: str = "",
    leave_request_id: int | None = None,
    note: str = "",
    actor: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO scheduling_leave_ledger (worker_id, kind, entry_kind, minutes, "
        "period, leave_request_id, note, actor, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            worker_id,
            kind,
            entry_kind,
            minutes,
            period,
            leave_request_id,
            note,
            actor_name(actor),
            now_ts(),
        ),
    )


def set_leave_policy(
    conn: sqlite3.Connection,
    worker_code: str,
    *,
    kind: str,
    minutes_per_month: int = 0,
    cap_minutes: int = 0,
    enforce_balance: bool | None = None,
    active: bool = True,
    actor: str | None = None,
) -> dict[str, Any]:
    """Create or replace a worker's leave policy for one kind.

    ``cap_minutes`` 0 means uncapped. ``enforce_balance`` defaults
    to enforced for annual leave and unenforced for other kinds.
    """
    require_scheduling_schema(conn)
    clean_kind = require_choice(kind, LEAVE_KINDS, field="leave kind")
    monthly = require_int_range(
        minutes_per_month, field="minutes per month", minimum=0, maximum=MAX_ACCRUAL_MINUTES
    )
    cap = require_int_range(
        cap_minutes, field="cap minutes", minimum=0, maximum=MAX_ACCRUAL_MINUTES
    )
    if enforce_balance is not None and not isinstance(enforce_balance, bool):
        raise ValidationError(f"enforce balance must be true or false, got {enforce_balance!r}")
    if not isinstance(active, bool):
        raise ValidationError(f"active must be true or false, got {active!r}")
    enforced = (clean_kind == "annual") if enforce_balance is None else enforce_balance
    with db_module.transaction(conn):
        worker = require_worker(conn, worker_code)
        stamp = now_ts()
        conn.execute(
            "INSERT INTO scheduling_leave_policies (worker_id, kind, minutes_per_month, "
            "cap_minutes, enforce_balance, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (worker_id, kind) DO UPDATE SET "
            "minutes_per_month = excluded.minutes_per_month, "
            "cap_minutes = excluded.cap_minutes, "
            "enforce_balance = excluded.enforce_balance, "
            "status = excluded.status, updated_at = excluded.updated_at",
            (
                int(worker["id"]),
                clean_kind,
                monthly,
                cap,
                1 if enforced else 0,
                "active" if active else "inactive",
                stamp,
                stamp,
            ),
        )
        audit.record(
            conn,
            actor=actor_name(actor),
            action="scheduling.leave.policy",
            entity="labour_worker",
            entity_id=int(worker["id"]),
            detail={
                "worker_code": worker["code"],
                "kind": clean_kind,
                "minutes_per_month": monthly,
                "cap_minutes": cap,
                "enforce_balance": enforced,
            },
        )
        return leave_balance(conn, str(worker["code"]), kind=clean_kind)


def leave_balance(
    conn: sqlite3.Connection, worker_code: str, *, kind: str = "annual"
) -> dict[str, Any]:
    """One worker's balance for one kind, from the ledger."""
    require_scheduling_schema(conn)
    clean_kind = require_choice(kind, LEAVE_KINDS, field="leave kind")
    worker = require_worker(conn, worker_code)
    policy = _policy(conn, int(worker["id"]), clean_kind)
    totals = conn.execute(
        "SELECT entry_kind, COALESCE(SUM(minutes), 0) AS total "
        "FROM scheduling_leave_ledger WHERE worker_id = ? AND kind = ? "
        "GROUP BY entry_kind",
        (int(worker["id"]), clean_kind),
    ).fetchall()
    by_kind = {str(row["entry_kind"]): int(row["total"]) for row in totals}
    return {
        "worker_code": worker["code"],
        "kind": clean_kind,
        "balance_minutes": sum(by_kind.values()),
        "accrued_minutes": by_kind.get("accrual", 0),
        "used_minutes": -by_kind.get("usage", 0),
        "adjusted_minutes": by_kind.get("adjustment", 0),
        "reversed_minutes": by_kind.get("reversal", 0),
        "enforce_balance": enforced(conn, int(worker["id"]), clean_kind),
        "minutes_per_month": int(policy["minutes_per_month"]) if policy else 0,
        "cap_minutes": int(policy["cap_minutes"]) if policy else 0,
        "policy_status": policy["status"] if policy else "",
    }


from frostline.scheduling_leave_balances import adjust_leave_balance as adjust_leave_balance  # noqa: E402, PLC0414
from frostline.scheduling_leave_balances import leave_balances as leave_balances  # noqa: E402, PLC0414
from frostline.scheduling_leave_balances import run_leave_accrual as run_leave_accrual  # noqa: E402, PLC0414
