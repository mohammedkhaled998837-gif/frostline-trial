"""Return authorization row lookups and payload shaping.

Shared by authorization, receiving, inspection, and closure so every
path renders an RMA the same way: line counters, outstanding and
awaiting-inspection quantities, and the suggested credit (restocked
value less the restocking fee). Re-exported from
:mod:`frostline.returns`, which remains the public entry point.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import NotFoundError
from frostline.money import format_cents, tax_cents
from frostline.render import row_to_dict
from frostline.validation import require_code


def _return_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = require_code(number, field="return number")
    row: sqlite3.Row | None = conn.execute(
        "SELECT r.*, c.code AS customer_code, o.reference AS order_reference "
        "FROM return_authorizations r JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN orders o ON o.id = r.order_id WHERE r.number = ?",
        (normalized,),
    ).fetchone()
    if row is None:
        raise NotFoundError("return authorization", normalized)
    return row


def _line_rows(conn: sqlite3.Connection, return_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT rl.*, p.sku AS sku, p.name AS product_name, "
            "lot.lot_code AS lot_code, rst.lot_code AS restock_lot_code, "
            "loc.code AS location_code FROM return_lines rl "
            "JOIN products p ON p.id = rl.product_id "
            "LEFT JOIN lots lot ON lot.id = rl.lot_id "
            "LEFT JOIN lots rst ON rst.id = rl.restock_lot_id "
            "LEFT JOIN locations loc ON loc.id = rl.location_id "
            "WHERE rl.return_id = ? ORDER BY rl.id",
            (return_id,),
        )
    )


def _line_dict(row: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(row)
    dispositioned = (
        int(row["restocked_qty"]) + int(row["quarantined_qty"]) + int(row["disposed_qty"])
    )
    result["dispositioned_qty"] = dispositioned
    result["awaiting_inspection_qty"] = int(row["received_qty"]) - dispositioned
    result["outstanding_qty"] = int(row["expected_qty"]) - int(row["received_qty"])
    result["restocked_value_cents"] = int(row["restocked_qty"]) * int(row["unit_value_cents"])
    return result


def _suggested_credit(conn: sqlite3.Connection, rma: sqlite3.Row) -> dict[str, int]:
    row = conn.execute(
        "SELECT COALESCE(SUM(restocked_qty * unit_value_cents), 0) AS value "
        "FROM return_lines WHERE return_id = ?",
        (rma["id"],),
    ).fetchone()
    value = int(row["value"])
    fee = tax_cents(value, int(rma["restock_fee_bp"]))
    return {
        "restocked_value_cents": value,
        "restock_fee_cents": fee,
        "suggested_credit_cents": value - fee,
    }


def _return_dict(conn: sqlite3.Connection, rma: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(rma)
    lines = [_line_dict(row) for row in _line_rows(conn, int(rma["id"]))]
    result["lines"] = lines
    for key in (
        "expected_qty",
        "received_qty",
        "restocked_qty",
        "quarantined_qty",
        "disposed_qty",
        "awaiting_inspection_qty",
        "outstanding_qty",
    ):
        result[key] = sum(int(line[key]) for line in lines)
    result.update(_suggested_credit(conn, rma))
    result["suggested_credit_display"] = format_cents(result["suggested_credit_cents"])
    return result
