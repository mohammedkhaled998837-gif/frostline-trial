"""Outbound orders: creation and draft editing.

Lifecycle: ``draft -> confirmed -> picking -> packed -> shipped ->
delivered``, with cancellation allowed from draft, confirmed, or
picking. The work is split by concern: shared lookups and detail
assembly in :mod:`frostline.orders_common`, the credit guard and
FEFO confirmation in :mod:`frostline.orders_allocation`, picking in
:mod:`frostline.orders_fulfilment`, and packing, shipping, delivery,
and cancellation in :mod:`frostline.orders_shipping`. Confirmation
names are re-exported here so callers have one import point for the
order lifecycle up to reservation.

The rules that matter operationally:

- A draft may be raised for an active or suspended customer (planning
  ahead is harmless), but a closed customer gets no new orders, and
  only an active customer can confirm.
- Duplicate product lines are merged by summing quantities, both at
  creation and when a line is added later, so allocation and picking
  see one line per product.
- Confirming allocates stock first-expired-first-out and reserves it.
  The default confirm is all-or-nothing; ``confirm_partial`` reserves
  what exists and reports the shortfall per line instead of failing.
- Picking decrements both on-hand and reserved units and writes a
  ``pick`` movement (negative quantity, from the pick location). The
  first pick moves a confirmed order into ``picking`` automatically.
  Shipping writes a ``ship`` movement with no locations: the units
  already left their location at pick time, so the ship row records
  the staging-to-carrier leg without double-counting location stock.
- Cancelling releases every reservation and returns already-picked
  units to their allocation locations (``return`` movements), so a
  cancelled order leaves stock exactly as it found it.
- Packing requires every line fully picked, unless the operator
  explicitly short-closes with ``allow_short`` and a note; a line with
  units still reserved can never be short-closed, because those units
  are still expected to be picked.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.orders_allocation import (
    confirm_order,
    confirm_partial,
    unpaid_balance_cents,
)
from frostline.orders_common import (
    ORDER_STATUSES,
    _customer_by_code,
    _order_row,
    _product_for_customer,
    _require_status,
    get_order,
)
from frostline.timeutil import normalize_ts, now_ts
from frostline.validation import (
    optional_text,
    require_code,
    require_int_range,
    require_positive_int,
)

__all__ = [
    "ORDER_STATUSES",
    "_customer_by_code",
    "add_line",
    "confirm_order",
    "confirm_partial",
    "create_order",
    "get_order",
    "unpaid_balance_cents",
    "update_order",
]

_audit = audit.entity_recorder("order", "order")


def create_order(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    reference: str,
    requested_ship_at: str | None = None,
    carrier: str | None = None,
    priority: int = 0,
    note: str | None = None,
    lines: list[tuple[str, int]] | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Create a draft order, optionally with ``(sku, qty)`` lines.

    Suspended customers may hold drafts; closed customers may not.
    Duplicate SKUs in ``lines`` are merged into one line.
    """
    customer = _customer_by_code(conn, customer_code)
    if customer["status"] == "closed":
        raise StateError(f"customer {customer['code']} is closed; no new orders can be raised")
    ref = require_code(reference, field="order reference")
    ship_at = (
        normalize_ts(requested_ship_at, field="requested ship time") if requested_ship_at else ""
    )
    prio = require_int_range(priority, field="priority", minimum=-100, maximum=100)
    merged: dict[int, int] = {}
    for sku, qty in lines or []:
        product = _product_for_customer(conn, int(customer["id"]), sku)
        if product["status"] != "active":
            raise StateError(f"product {product['sku']} is {product['status']}")
        merged[int(product["id"])] = merged.get(int(product["id"]), 0) + (
            require_positive_int(qty, field="quantity")
        )
    with db.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM orders WHERE UPPER(reference) = ?", (ref,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"order reference {ref} already exists")
        cursor = conn.execute(
            "INSERT INTO orders (customer_id, reference, status, requested_ship_at, "
            "carrier, priority, note, created_at) VALUES (?, ?, 'draft', ?, ?, ?, ?, ?)",
            (
                customer["id"],
                ref,
                ship_at,
                optional_text(carrier, field="carrier", max_length=100),
                prio,
                optional_text(note, field="note"),
                now_ts(),
            ),
        )
        order_id = int(cursor.lastrowid or 0)
        for product_id, qty in merged.items():
            conn.execute(
                "INSERT INTO order_lines (order_id, product_id, qty_ordered) VALUES (?, ?, ?)",
                (order_id, product_id, qty),
            )
        _audit(conn, actor, "create", ref, {"customer": customer["code"], "lines": len(merged)})
    return get_order(conn, ref)


def add_line(
    conn: sqlite3.Connection,
    *,
    reference: str,
    sku: str,
    qty: int,
    actor: str | None = None,
) -> dict[str, Any]:
    """Add units of a product to a draft order, merging duplicates."""
    order = _order_row(conn, reference)
    _require_status(order, ("draft",), "add lines to")
    product = _product_for_customer(conn, int(order["customer_id"]), sku)
    if product["status"] != "active":
        raise StateError(f"product {product['sku']} is {product['status']}")
    amount = require_positive_int(qty, field="quantity")
    with db.transaction(conn):
        line = conn.execute(
            "SELECT id FROM order_lines WHERE order_id = ? AND product_id = ?",
            (order["id"], product["id"]),
        ).fetchone()
        if line is None:
            conn.execute(
                "INSERT INTO order_lines (order_id, product_id, qty_ordered) VALUES (?, ?, ?)",
                (order["id"], product["id"], amount),
            )
        else:
            conn.execute(
                "UPDATE order_lines SET qty_ordered = qty_ordered + ? WHERE id = ?",
                (amount, line["id"]),
            )
        _audit(conn, actor, "add_line", order["reference"], {"sku": product["sku"], "qty": amount})
    return get_order(conn, str(order["reference"]))


def update_order(
    conn: sqlite3.Connection,
    *,
    reference: str,
    requested_ship_at: str | None = None,
    carrier: str | None = None,
    priority: int | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Adjust scheduling fields while the order is draft or confirmed."""
    order = _order_row(conn, reference)
    _require_status(order, ("draft", "confirmed"), "update")
    updates: dict[str, Any] = {}
    if requested_ship_at is not None:
        updates["requested_ship_at"] = (
            normalize_ts(requested_ship_at, field="requested ship time")
            if requested_ship_at
            else ""
        )
    if carrier is not None:
        updates["carrier"] = optional_text(carrier, field="carrier", max_length=100)
    if priority is not None:
        updates["priority"] = require_int_range(
            priority, field="priority", minimum=-100, maximum=100
        )
    if note is not None:
        updates["note"] = optional_text(note, field="note")
    if not updates:
        raise ValidationError("nothing to update: pass at least one field")
    assignments = ", ".join(f"{column} = ?" for column in updates)
    with db.transaction(conn):
        conn.execute(
            f"UPDATE orders SET {assignments} WHERE id = ?",  # noqa: S608
            [*updates.values(), order["id"]],
        )
        _audit(conn, actor, "update", order["reference"], {"fields": sorted(updates)})
    return get_order(conn, str(order["reference"]))
