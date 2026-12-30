"""Ledger arithmetic shared by pallet services and reports.

Stock, repair pool, and customer balances are computed from the
movement ledger every time, never stored as counters. The formulas
live here once so the movement guards, the balance report, and the
verification replay can never disagree about what a movement means.
See ``pallets`` for the balance model in full.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.errors import NotFoundError
from frostline.money import format_money
from frostline.render import row_to_dict
from frostline.validation import require_code

MOVEMENT_KINDS = (
    "received_in",
    "shipped_out",
    "returned",
    "damaged",
    "lost",
    "repaired",
)
REFERENCE_KINDS = ("receipt", "order", "transfer", "manual")
TYPE_STATUSES = ("active", "retired")
WRITE_OFF_KINDS = ("damaged", "lost")
# Kinds that credit a customer's balance back toward zero.
CREDIT_KINDS = ("returned", "received_in", "damaged", "lost")

audit_pallet_type = audit.entity_recorder("pallet_type", "pallet.type")
audit_pallet_movement = audit.entity_recorder("pallet_movement", "pallet")


def require_type(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    normalized = require_code(code, field="pallet type code")
    row = conn.execute("SELECT * FROM pallet_types WHERE code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("pallet type", normalized)
    return row  # type: ignore[no-any-return]


def enrich_type(row: sqlite3.Row) -> dict[str, Any]:
    record = row_to_dict(row)
    record["exchangeable"] = bool(record["exchangeable"])
    record["deposit"] = format_money(int(record["deposit_cents"]))
    return record


def kind_sums(
    conn: sqlite3.Connection,
    pallet_type_id: int,
    *,
    customer_id: int | None = None,
    warehouse_only: bool = False,
) -> dict[str, int]:
    """Ledger totals per kind, optionally scoped to one side."""
    clauses = ["pallet_type_id = ?"]
    params: list[object] = [pallet_type_id]
    if customer_id is not None:
        clauses.append("customer_id = ?")
        params.append(customer_id)
    if warehouse_only:
        clauses.append("customer_id IS NULL")
    rows = conn.execute(
        "SELECT kind, SUM(qty) AS total FROM pallet_movements "  # noqa: S608
        f"WHERE {' AND '.join(clauses)} GROUP BY kind",
        params,
    ).fetchall()
    return {str(row["kind"]): int(row["total"]) for row in rows}


def stock(conn: sqlite3.Connection, pallet_type_id: int) -> int:
    """Usable pallets physically on site, from the ledger."""
    totals = kind_sums(conn, pallet_type_id)
    warehouse = kind_sums(conn, pallet_type_id, warehouse_only=True)
    return (
        totals.get("received_in", 0)
        + totals.get("returned", 0)
        - totals.get("shipped_out", 0)
        - warehouse.get("damaged", 0)
        - warehouse.get("lost", 0)
        + totals.get("repaired", 0)
    )


def repair_pool(conn: sqlite3.Connection, pallet_type_id: int) -> int:
    """Warehouse-damaged pallets not yet repaired back into stock."""
    warehouse = kind_sums(conn, pallet_type_id, warehouse_only=True)
    totals = kind_sums(conn, pallet_type_id)
    return warehouse.get("damaged", 0) - totals.get("repaired", 0)


def balance(conn: sqlite3.Connection, pallet_type_id: int, customer_id: int) -> int:
    """Pallets the customer owes the warehouse (negative: warehouse owes)."""
    totals = kind_sums(conn, pallet_type_id, customer_id=customer_id)
    return (
        totals.get("shipped_out", 0)
        - totals.get("returned", 0)
        - totals.get("received_in", 0)
        - totals.get("damaged", 0)
        - totals.get("lost", 0)
    )


def movement_record(row: sqlite3.Row) -> dict[str, Any]:
    """One ledger row as a dict, with codes instead of bare ids."""
    record = row_to_dict(row)
    record["customer_code"] = record["customer_code"] or ""
    return record
