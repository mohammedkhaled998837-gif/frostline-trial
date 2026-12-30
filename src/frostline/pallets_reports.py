"""Pallet reports: balances, deposit liability, aging, verification.

Everything here is read-only and computed from the movement ledger,
so a report can never disagree with the guards that accepted the
movements. Sign convention, repeated because money depends on it: a
positive customer balance means the customer owes the warehouse
pallets (and the deposit value behind them); a negative balance
means the warehouse owes the customer pallets back. Liability rows
keep that sign in exact cents, and the liability report shows gross
amounts both ways instead of hiding one side inside a net figure.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.catalog import require_customer
from frostline.money import format_money
from frostline.pallets_common import (
    MOVEMENT_KINDS,
    balance,
    kind_sums,
    repair_pool,
    require_type,
    stock,
)
from frostline.pallets_schema import require_pallets_schema

__all__ = [
    "AGING_BUCKETS",
    "aging_report",
    "balance_report",
    "customer_balance",
    "deposit_liability",
    "stock_on_hand",
    "verify_pallets",
]


def stock_on_hand(conn: sqlite3.Connection, type_code: str) -> dict[str, Any]:
    """Stock, repair pool, and per-kind ledger totals for one type."""
    require_pallets_schema(conn)
    pallet_type = require_type(conn, type_code)
    type_id = int(pallet_type["id"])
    totals = kind_sums(conn, type_id)
    return {
        "pallet_type_code": str(pallet_type["code"]),
        "exchangeable": bool(pallet_type["exchangeable"]),
        "status": str(pallet_type["status"]),
        "stock_on_hand": stock(conn, type_id),
        "repair_pool": repair_pool(conn, type_id),
        "totals_by_kind": {kind: totals.get(kind, 0) for kind in MOVEMENT_KINDS},
    }


def _balance_row(customer_code: str, pallet_type: sqlite3.Row, owed: int) -> dict[str, Any]:
    deposit = int(pallet_type["deposit_cents"])
    return {
        "customer_code": customer_code,
        "pallet_type_code": str(pallet_type["code"]),
        "balance": owed,
        "owed_by": "customer" if owed > 0 else "warehouse" if owed < 0 else "none",
        "deposit_cents": deposit,
        "liability_cents": owed * deposit,
        "liability": format_money(owed * deposit),
    }


def customer_balance(
    conn: sqlite3.Connection,
    customer_code: str,
    *,
    type_code: str | None = None,
) -> list[dict[str, Any]]:
    """Exchange balance per pallet type for one customer.

    Only exchangeable types appear, and only types the customer has
    movements on unless a specific type is asked for. ``owed_by``
    spells out the sign so nobody has to guess who must return what.
    """
    require_pallets_schema(conn)
    customer = require_customer(conn, customer_code)
    if type_code is not None:
        asked = require_type(conn, type_code)
        types = [asked] if asked["exchangeable"] else []
    else:
        types = conn.execute(
            "SELECT DISTINCT t.* FROM pallet_types t "
            "JOIN pallet_movements m ON m.pallet_type_id = t.id "
            "WHERE m.customer_id = ? AND t.exchangeable = 1 ORDER BY t.code",
            (int(customer["id"]),),
        ).fetchall()
    return [
        _balance_row(
            str(customer["code"]),
            pallet_type,
            balance(conn, int(pallet_type["id"]), int(customer["id"])),
        )
        for pallet_type in types
    ]


def balance_report(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every non-zero customer balance, by customer then type."""
    require_pallets_schema(conn)
    pairs = conn.execute(
        "SELECT DISTINCT c.code AS customer_code, c.id AS customer_id, t.* "
        "FROM pallet_movements m "
        "JOIN customers c ON c.id = m.customer_id "
        "JOIN pallet_types t ON t.id = m.pallet_type_id "
        "WHERE t.exchangeable = 1 ORDER BY c.code, t.code"
    ).fetchall()
    rows = []
    for pair in pairs:
        owed = balance(conn, int(pair["id"]), int(pair["customer_id"]))
        if owed != 0:
            rows.append(_balance_row(str(pair["customer_code"]), pair, owed))
    return rows


def deposit_liability(conn: sqlite3.Connection) -> dict[str, Any]:
    """Deposit value behind outstanding balances, gross both ways.

    ``owed_by_customers_cents`` is the deposit value of pallets
    customers still hold; ``owed_to_customers_cents`` is the value of
    customer pallets sitting in the warehouse pool. The net is shown
    as well, but never instead of the gross figures: netting a
    customer who owes 500 pallets against another who is owed 500
    would claim nobody owes anything.
    """
    rows = balance_report(conn)
    owed_by = sum(row["liability_cents"] for row in rows if row["liability_cents"] > 0)
    owed_to = -sum(row["liability_cents"] for row in rows if row["liability_cents"] < 0)
    customers: dict[str, dict[str, Any]] = {}
    for row in rows:
        entry = customers.setdefault(
            row["customer_code"],
            {
                "customer_code": row["customer_code"],
                "pallets_owed_by_customer": 0,
                "pallets_owed_to_customer": 0,
                "liability_cents": 0,
            },
        )
        if row["balance"] > 0:
            entry["pallets_owed_by_customer"] += row["balance"]
        else:
            entry["pallets_owed_to_customer"] += -row["balance"]
        entry["liability_cents"] += row["liability_cents"]
    for entry in customers.values():
        entry["liability"] = format_money(int(entry["liability_cents"]))
    return {
        "owed_by_customers_cents": owed_by,
        "owed_by_customers": format_money(owed_by),
        "owed_to_customers_cents": owed_to,
        "owed_to_customers": format_money(owed_to),
        "net_liability_cents": owed_by - owed_to,
        "net_liability": format_money(owed_by - owed_to),
        "customers": [customers[code] for code in sorted(customers)],
        "balances": rows,
    }


# Aging and ledger verification live in sibling modules;
# re-exported here so ``pallets_reports`` remains the one import
# surface.
from frostline.pallets_aging import AGING_BUCKETS, aging_report  # noqa: E402
from frostline.pallets_verify import (  # noqa: E402, F401
    _apply_step,
    _replay_step,
    verify_pallets,
)
