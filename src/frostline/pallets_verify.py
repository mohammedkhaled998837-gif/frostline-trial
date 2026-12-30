"""Pallet ledger verification: chronological replay of movements.

Split from :mod:`frostline.pallets_reports`; ``pallets_reports``
re-exports :func:`verify_pallets` so callers have one import
surface. Read-only and computed from the movement ledger, like the
rest of the pallet reports.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.pallets_common import CREDIT_KINDS, MOVEMENT_KINDS
from frostline.pallets_schema import require_pallets_schema


def verify_pallets(conn: sqlite3.Connection) -> dict[str, Any]:
    """Replay the ledger chronologically and report invariant breaks.

    Insert-time guards judge today's totals, so a backdated movement
    or a direct database edit can leave history that never could
    have happened: stock dipping negative, repairs exceeding the
    damaged pool, a write-off larger than the customer owed at that
    moment, or customer movements on a non-exchangeable type. This
    replay finds each break at the movement that caused it, the same
    way ``verify_inventory`` reconciles lots against their ledger.
    """
    require_pallets_schema(conn)
    types = conn.execute("SELECT * FROM pallet_types ORDER BY code").fetchall()
    violations: list[dict[str, Any]] = []
    summaries = []
    movements_checked = 0
    for pallet_type in types:
        type_id = int(pallet_type["id"])
        exchangeable = bool(pallet_type["exchangeable"])
        rows = conn.execute(
            "SELECT m.*, c.code AS customer_code FROM pallet_movements m "
            "LEFT JOIN customers c ON c.id = m.customer_id "
            "WHERE m.pallet_type_id = ? ORDER BY m.occurred_at, m.id",
            (type_id,),
        ).fetchall()
        on_hand = 0
        pool = 0
        balances: dict[int, int] = {}
        for row in rows:
            movements_checked += 1
            kind = str(row["kind"])
            qty = int(row["qty"])
            customer_id = row["customer_id"]
            problems = _replay_step(
                kind=kind,
                qty=qty,
                exchangeable=exchangeable,
                has_customer=customer_id is not None,
                on_hand=on_hand,
                pool=pool,
                owed=balances.get(int(customer_id), 0) if customer_id is not None else 0,
            )
            violations.extend(
                {
                    "pallet_type_code": str(pallet_type["code"]),
                    "movement_id": int(row["id"]),
                    "kind": kind,
                    "qty": qty,
                    "customer_code": str(row["customer_code"] or ""),
                    "occurred_at": str(row["occurred_at"]),
                    "problem": problem,
                }
                for problem in problems
            )
            on_hand, pool = _apply_step(
                kind=kind,
                qty=qty,
                has_customer=customer_id is not None,
                on_hand=on_hand,
                pool=pool,
            )
            if customer_id is not None:
                key = int(customer_id)
                delta = qty if kind == "shipped_out" else -qty if kind in CREDIT_KINDS else 0
                balances[key] = balances.get(key, 0) + delta
        summaries.append(
            {
                "pallet_type_code": str(pallet_type["code"]),
                "stock_on_hand": on_hand,
                "repair_pool": pool,
                "customers_with_balance": sum(1 for value in balances.values() if value != 0),
            }
        )
    return {
        "ok": not violations,
        "types_checked": len(types),
        "movements_checked": movements_checked,
        "violations": violations,
        "types": summaries,
    }


def _replay_step(
    *,
    kind: str,
    qty: int,
    exchangeable: bool,
    has_customer: bool,
    on_hand: int,
    pool: int,
    owed: int,
) -> list[str]:
    problems = []
    if kind not in MOVEMENT_KINDS:
        problems.append(f"unknown movement kind {kind!r}")
    if qty <= 0:
        problems.append(f"movement qty {qty} is not positive")
    if not exchangeable and has_customer:
        problems.append("customer named on a non-exchangeable pallet type")
    if not exchangeable and kind == "returned":
        problems.append("returned movement on a non-exchangeable pallet type")
    if kind in ("shipped_out", "returned") and exchangeable and not has_customer:
        problems.append(f"{kind} movement without a customer")
    if kind == "repaired" and has_customer:
        problems.append("repaired movement naming a customer")
    if kind == "shipped_out" and qty > on_hand:
        problems.append(f"shipped {qty} with only {on_hand} on hand")
    if kind in ("damaged", "lost") and not has_customer and qty > on_hand:
        problems.append(f"wrote off {qty} at the warehouse with only {on_hand} on hand")
    if kind in ("damaged", "lost") and has_customer and qty > owed:
        problems.append(f"wrote off {qty} for a customer who owed {owed}")
    if kind == "repaired" and qty > pool:
        problems.append(f"repaired {qty} with only {pool} awaiting repair")
    return problems


def _apply_step(
    *, kind: str, qty: int, has_customer: bool, on_hand: int, pool: int
) -> tuple[int, int]:
    if kind in ("received_in", "returned"):
        on_hand += qty
    elif kind == "shipped_out":
        on_hand -= qty
    elif kind in ("damaged", "lost") and not has_customer:
        on_hand -= qty
        if kind == "damaged":
            pool += qty
    elif kind == "repaired":
        on_hand += qty
        pool -= qty
    return on_hand, pool
