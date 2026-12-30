"""Purchase-order vocabulary, presentation, and read paths.

Split from :mod:`frostline.purchasing` at the read seam: this module
owns the order statuses and limits, line validation, row
presentation, and the get/list reads; ``purchasing`` keeps the write
lifecycle and re-exports these names so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any, cast

from frostline.errors import NotFoundError, ValidationError
from frostline.money import format_cents
from frostline.purchasing_schema import require_purchasing_schema
from frostline.validation import (
    optional_text,
    pagination_params,
    require_code,
    require_int_range,
    require_text,
    status_search_clauses,
    where_clause,
)

PO_STATUSES = ("draft", "approved", "partially_received", "received", "cancelled")
MAX_QTY = 10_000_000
MAX_UNIT_CENTS = 100_000_000
MAX_LINE_CENTS = 10**12
MAX_LINES = 1000


def _qty(value: int, *, field: str = "quantity") -> int:
    return require_int_range(value, field=field, minimum=1, maximum=MAX_QTY)


def _unit_cents(value: int) -> int:
    return require_int_range(value, field="unit_cents", minimum=0, maximum=MAX_UNIT_CENTS)


def _line_amount(qty: int, unit_cents: int) -> int:
    amount = qty * unit_cents
    if amount > MAX_LINE_CENTS:
        raise ValidationError(f"line amount {amount} cents is implausibly large")
    return amount


# -- purchase orders ---------------------------------------------------


def _po_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    cleaned = require_text(number, field="purchase order number", max_length=64).upper()
    row = conn.execute(
        "SELECT po.*, s.code AS supplier_code, s.name AS supplier_name "
        "FROM purchase_orders po JOIN suppliers s ON s.id = po.supplier_id "
        "WHERE po.number = ?",
        (cleaned,),
    ).fetchone()
    if row is None:
        raise NotFoundError("purchase order", cleaned)
    return cast(sqlite3.Row, row)


def _po_lines(conn: sqlite3.Connection, po_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM purchase_order_lines WHERE purchase_order_id = ? ORDER BY line_no",
        (po_id,),
    ).fetchall()


def _present_line(row: sqlite3.Row) -> dict[str, Any]:
    ordered = int(row["qty_ordered"])
    received = int(row["qty_received"])
    return {
        "line_no": int(row["line_no"]),
        "item_code": row["item_code"],
        "description": row["description"],
        "qty_ordered": ordered,
        "unit_cents": int(row["unit_cents"]),
        "amount_cents": ordered * int(row["unit_cents"]),
        "qty_received": received,
        "qty_rejected": int(row["qty_rejected"]),
        "qty_outstanding": max(0, ordered - received),
        "qty_over": max(0, received - ordered),
    }


def _present_po(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    lines = [_present_line(line) for line in _po_lines(conn, int(row["id"]))]
    total = sum(line["amount_cents"] for line in lines)
    return {
        "number": row["number"],
        "supplier_code": row["supplier_code"],
        "supplier_name": row["supplier_name"],
        "status": row["status"],
        "expected_at": row["expected_at"],
        "note": row["note"],
        "lines": lines,
        "total_cents": total,
        "total_display": format_cents(total),
        "created_at": row["created_at"],
        "approved_at": row["approved_at"],
        "cancelled_at": row["cancelled_at"],
        "cancel_reason": row["cancel_reason"],
    }


def _clean_order_line(raw: Mapping[str, Any]) -> tuple[str, str, int, int]:
    if not isinstance(raw, Mapping):
        raise ValidationError(f"order line must be a mapping, got {raw!r}")
    item = require_code(raw.get("item_code", ""), field="item code")
    description = optional_text(raw.get("description"), field="description")
    qty = _qty(raw.get("qty", 0))
    unit = _unit_cents(raw.get("unit_cents", 0))
    _line_amount(qty, unit)
    return item, description, qty, unit


def get_purchase_order(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    require_purchasing_schema(conn)
    return _present_po(conn, _po_row(conn, number))


def list_purchase_orders(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    supplier_code: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    require_purchasing_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=PO_STATUSES,
        field="purchase order status",
        search=None,
        search_columns=(),
        status_column="po.status",
    )
    if supplier_code is not None:
        clauses.append("s.code = ?")
        params.append(require_code(supplier_code, field="supplier code"))
    where = where_clause(clauses)
    rows = conn.execute(
        "SELECT po.*, s.code AS supplier_code, s.name AS supplier_name "  # noqa: S608  # noqa: S608
        f"FROM purchase_orders po JOIN suppliers s ON s.id = po.supplier_id {where} "
        "ORDER BY po.number DESC LIMIT ? OFFSET ?",
        (*params, *pagination_params(limit, offset)),
    ).fetchall()
    return [_present_po(conn, row) for row in rows]
