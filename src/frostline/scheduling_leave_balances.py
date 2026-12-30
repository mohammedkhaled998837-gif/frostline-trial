"""Leave balance listing, adjustments, and monthly accrual.

The ledger primitives, policies, and single-worker balance live in
:mod:`frostline.scheduling_balances`; this module lists balances
across workers, records signed corrections, and credits one month's
accrual to every active policy.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.labour import require_worker
from frostline.scheduling_balances import (
    LEAVE_KINDS,
    MAX_ACCRUAL_MINUTES,
    balance_minutes,
    leave_balance,
    ledger_entry,
)
from frostline.scheduling_common import worker_code
from frostline.scheduling_schema import require_scheduling_schema
from frostline.timeutil import today_utc
from frostline.validation import (
    actor_name,
    capped_limit,
    require_choice,
    require_int_range,
    require_text,
)


def leave_balances(
    conn: sqlite3.Connection, *, kind: str | None = None, limit: int = 500
) -> list[dict[str, Any]]:
    """Balances for every worker who has a policy or ledger history."""
    require_scheduling_schema(conn)
    capped = capped_limit(limit, maximum=2000)
    kinds = [require_choice(kind, LEAVE_KINDS, field="leave kind")] if kind else list(LEAVE_KINDS)
    rows = conn.execute(
        "SELECT DISTINCT worker_id FROM ("
        "SELECT worker_id FROM scheduling_leave_policies "
        "UNION SELECT worker_id FROM scheduling_leave_ledger) ORDER BY worker_id LIMIT ?",
        (capped,),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        code = worker_code(conn, int(row["worker_id"]))
        for leave_kind in kinds:
            balance = leave_balance(conn, code, kind=leave_kind)
            if balance["policy_status"] or balance["balance_minutes"] or balance["used_minutes"]:
                result.append(balance)
    return result


def adjust_leave_balance(
    conn: sqlite3.Connection,
    worker_code: str,
    *,
    kind: str,
    minutes: int,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Correct a balance with a signed adjustment, reason recorded."""
    require_scheduling_schema(conn)
    clean_kind = require_choice(kind, LEAVE_KINDS, field="leave kind")
    clean_minutes = require_int_range(
        minutes,
        field="adjustment minutes",
        minimum=-MAX_ACCRUAL_MINUTES,
        maximum=MAX_ACCRUAL_MINUTES,
    )
    if clean_minutes == 0:
        raise ValidationError("adjustment minutes must not be zero")
    clean_note = require_text(note, field="adjustment note")
    with db_module.transaction(conn):
        worker = require_worker(conn, worker_code)
        ledger_entry(
            conn,
            worker_id=int(worker["id"]),
            kind=clean_kind,
            entry_kind="adjustment",
            minutes=clean_minutes,
            note=clean_note,
            actor=actor,
        )
        audit.record(
            conn,
            actor=actor_name(actor),
            action="scheduling.leave.adjust",
            entity="labour_worker",
            entity_id=int(worker["id"]),
            detail={"worker_code": worker["code"], "kind": clean_kind, "minutes": clean_minutes},
        )
        return leave_balance(conn, str(worker["code"]), kind=clean_kind)


def run_leave_accrual(
    conn: sqlite3.Connection,
    *,
    period: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Credit one month's accrual to every active leave policy.

    ``period`` is ``YYYY-MM`` (default: the current UTC month).
    Idempotent per worker, kind, and period: re-running a month
    credits nobody twice. A cap truncates the credit to the room
    left under it, and the truncation is reported, not hidden.
    Workers who have left accrue nothing.
    """
    require_scheduling_schema(conn)
    if period is None:
        today = today_utc()
        clean_period = f"{today.year:04d}-{today.month:02d}"
    else:
        text = require_text(period, field="accrual period", max_length=7)
        parts = text.split("-")
        if (
            len(parts) != 2
            or len(parts[0]) != 4
            or len(parts[1]) != 2
            or not parts[0].isascii()
            or not parts[1].isascii()
            or not parts[0].isdigit()
            or not parts[1].isdigit()
            or not 1 <= int(parts[1]) <= 12
            or int(parts[0]) < 1
        ):
            raise ValidationError(f"accrual period must be YYYY-MM, got {period!r}")
        clean_period = text
    credited: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    with db_module.transaction(conn):
        policies = conn.execute(
            "SELECT p.*, w.code AS worker_code, w.status AS worker_status "
            "FROM scheduling_leave_policies p "
            "JOIN labour_workers w ON w.id = p.worker_id "
            "WHERE p.status = 'active' AND p.minutes_per_month > 0 "
            "ORDER BY w.code, p.kind"
        ).fetchall()
        for policy in policies:
            base = {"worker_code": policy["worker_code"], "kind": policy["kind"]}
            if policy["worker_status"] == "left":
                skipped.append({**base, "reason": "worker_left"})
                continue
            done = conn.execute(
                "SELECT id FROM scheduling_leave_ledger WHERE worker_id = ? AND kind = ? "
                "AND entry_kind = 'accrual' AND period = ?",
                (int(policy["worker_id"]), policy["kind"], clean_period),
            ).fetchone()
            if done is not None:
                skipped.append({**base, "reason": "already_accrued"})
                continue
            amount = int(policy["minutes_per_month"])
            cap = int(policy["cap_minutes"])
            if cap:
                room = cap - balance_minutes(conn, int(policy["worker_id"]), str(policy["kind"]))
                amount = min(amount, max(room, 0))
            if amount == 0:
                skipped.append({**base, "reason": "at_cap"})
                continue
            ledger_entry(
                conn,
                worker_id=int(policy["worker_id"]),
                kind=str(policy["kind"]),
                entry_kind="accrual",
                minutes=amount,
                period=clean_period,
                note=f"monthly accrual {clean_period}",
                actor=actor,
            )
            credited.append(
                {
                    **base,
                    "minutes": amount,
                    "truncated_minutes": int(policy["minutes_per_month"]) - amount,
                    "balance_minutes": balance_minutes(
                        conn, int(policy["worker_id"]), str(policy["kind"])
                    ),
                }
            )
        audit.record(
            conn,
            actor=actor_name(actor),
            action="scheduling.leave.accrual",
            entity="scheduling_leave_ledger",
            entity_id=clean_period,
            detail={"period": clean_period, "credited": len(credited), "skipped": len(skipped)},
        )
    return {"period": clean_period, "credited": credited, "skipped": skipped}
