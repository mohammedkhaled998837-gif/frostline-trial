"""Return authorization: raising an RMA against a customer.

Split from :mod:`frostline.returns` (shared status helpers and the
re-exports) at the authorization seam; ``returns`` re-exports these
names so callers see one module. The optional source order and the
return lines are validated inside the write transaction, so the
cumulative authorized quantity per product can never pass what
actually shipped.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from frostline import db as db_module
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.inventory_common import customer_row, product_row
from frostline.numbering import next_document_number
from frostline.returns_rows import _return_dict, _return_row
from frostline.returns_schema import require_returns_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    require_code,
    require_non_negative_int,
    require_positive_int,
    require_text,
)


def _next_number(conn: sqlite3.Connection) -> str:
    """Next ``RMA-YYYY-NNNN``, reconciled against numbers already issued."""
    return next_document_number(conn, prefix="RMA", table="return_authorizations")


def _linked_order(
    conn: sqlite3.Connection, customer: sqlite3.Row, order_reference: str
) -> sqlite3.Row:
    """Resolve the optional source order, judged inside the transaction."""
    reference = require_code(order_reference, field="order reference")
    order: sqlite3.Row | None = conn.execute(
        "SELECT * FROM orders WHERE reference = ?", (reference,)
    ).fetchone()
    if order is None:
        raise NotFoundError("order", reference)
    if int(order["customer_id"]) != int(customer["id"]):
        raise ConflictError(
            f"order {reference} belongs to another customer, not {customer['code']}"
        )
    if str(order["status"]) not in ("shipped", "delivered"):
        raise StateError(
            f"order {reference} is {order['status']}; only shipped or "
            "delivered orders can be returned against"
        )
    return order


def _prepare_lines(
    conn: sqlite3.Connection,
    customer: sqlite3.Row,
    order: sqlite3.Row | None,
    lines: Sequence[Mapping[str, Any]],
) -> list[tuple[sqlite3.Row, int, int]]:
    """Validate return lines against the customer and optional order."""
    seen: set[str] = set()
    prepared: list[tuple[sqlite3.Row, int, int]] = []
    for entry in lines:
        raw_sku = entry.get("sku", "")
        if not isinstance(raw_sku, str):
            raise ValidationError(f"sku must be a string, got {raw_sku!r}")
        sku = require_code(raw_sku, field="sku")
        if sku in seen:
            raise ValidationError(f"duplicate return line for sku {sku}; combine them")
        seen.add(sku)
        # No int() coercion: True, 1.9, and "5" are hostile numbers,
        # not quantities an operator typed into a typed field.
        qty = require_positive_int(entry.get("qty", 0), field=f"qty for {sku}")
        value = require_non_negative_int(
            entry.get("unit_value_cents", 0),
            field=f"unit_value_cents for {sku}",
        )
        product = product_row(conn, str(customer["code"]), sku)
        if order is not None:
            shipped = conn.execute(
                "SELECT COALESCE(SUM(qty_shipped), 0) AS shipped FROM order_lines "
                "WHERE order_id = ? AND product_id = ?",
                (order["id"], product["id"]),
            ).fetchone()
            already = conn.execute(
                "SELECT COALESCE(SUM(rl.expected_qty), 0) AS authorized "
                "FROM return_lines rl JOIN return_authorizations r "
                "ON r.id = rl.return_id WHERE r.order_id = ? "
                "AND rl.product_id = ? AND r.status != 'cancelled'",
                (order["id"], product["id"]),
            ).fetchone()
            if int(shipped["shipped"]) == 0:
                raise ConflictError(f"sku {sku} was not shipped on order {order['reference']}")
            if int(already["authorized"]) + qty > int(shipped["shipped"]):
                raise ConflictError(
                    f"returning {qty} of {sku} would exceed the "
                    f"{shipped['shipped']} shipped on order {order['reference']} "
                    f"({already['authorized']} already authorized)"
                )
        prepared.append((product, qty, value))
    return prepared


def authorize_return(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    lines: Sequence[Mapping[str, Any]],
    reason: str,
    order_reference: str | None = None,
    restock_fee_bp: int = 0,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Authorize a return; ``lines`` carry sku, qty, unit_value_cents.

    When an order is linked it must belong to the customer and be
    shipped or delivered, every line must be on it, and the cumulative
    authorized quantity per product (across non-cancelled RMAs) may
    not exceed what actually shipped.
    """
    require_returns_schema(conn)
    clean_reason = require_text(reason, field="reason", max_length=500)
    fee_bp = require_non_negative_int(restock_fee_bp, field="restock_fee_bp")
    if fee_bp > 10000:
        raise ValidationError(f"restock_fee_bp must be at most 10000, got {fee_bp}")
    if not lines:
        raise ValidationError("a return needs at least one line")
    with db_module.transaction(conn):
        customer = customer_row(conn, customer_code)
        if str(customer["status"]) == "closed":
            raise StateError(f"customer {customer['code']} is closed; returns cannot be authorized")
        order = (
            _linked_order(conn, customer, order_reference) if order_reference is not None else None
        )
        prepared = _prepare_lines(conn, customer, order, lines)
        number = _next_number(conn)
        cursor = conn.execute(
            "INSERT INTO return_authorizations (number, customer_id, order_id, "
            "status, reason, restock_fee_bp, note, authorized_at, created_at, "
            "updated_at) VALUES (?, ?, ?, 'authorized', ?, ?, ?, ?, ?, ?)",
            (
                number,
                customer["id"],
                order["id"] if order is not None else None,
                clean_reason,
                fee_bp,
                optional_text(note, field="note", max_length=500),
                now_ts(),
                now_ts(),
                now_ts(),
            ),
        )
        return_id = int(cursor.lastrowid or 0)
        for product, qty, value in prepared:
            conn.execute(
                "INSERT INTO return_lines (return_id, product_id, expected_qty, "
                "unit_value_cents) VALUES (?, ?, ?, ?)",
                (return_id, product["id"], qty, value),
            )
        audit_return(
            conn,
            actor,
            "authorize",
            number,
            {
                "customer": str(customer["code"]),
                "order": str(order["reference"]) if order is not None else "",
                "lines": [
                    {"sku": str(p["sku"]), "qty": q, "unit_value_cents": v} for p, q, v in prepared
                ],
                "restock_fee_bp": fee_bp,
            },
        )
        return _return_dict(conn, _return_row(conn, number))


# Imported here, not at module level: returns re-exports the names
# above, so a top-level import of its audit recorder would cycle.
from frostline.returns import audit_return  # noqa: E402
