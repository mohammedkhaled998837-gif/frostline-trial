"""Cross-dock allocation and dispatch.

Split from :mod:`frostline.crossdock` at the point where staged
units start being promised to outbound orders. Allocation reserves
staging stock explicitly (FEFO confirmation never touches dock
locations) and dispatch picks through the ordinary order path.
Dispatch itself lives in :mod:`frostline.crossdock_shipping` and is
re-exported below. Diversion, exception holds, and cancellation live in
:mod:`frostline.crossdock_exceptions` and are re-exported below, so
callers keep one import point.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.crossdock_reports import flow_row, get_flow, lane_row
from frostline.crossdock_schema import require_crossdock_schema
from frostline.crossdock_shipping import _audit
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.orders_allocation import _check_credit
from frostline.orders_common import _order_row
from frostline.timeutil import now_ts
from frostline.validation import require_positive_int

_order_audit = audit.entity_recorder("order", "order")


def _target_order_line(
    conn: sqlite3.Connection, flow: sqlite3.Row, order_reference: str | None
) -> tuple[sqlite3.Row, sqlite3.Row, int]:
    """Resolve the order and product line a flow will allocate to.

    Returns the order, its line for the flow's product, and how many
    units that line is still short (ordered minus picked minus
    already reserved, from storage or cross-dock alike).
    """
    reference = order_reference or str(flow["order_reference"] or "")
    if not reference:
        raise ValidationError(f"flow {flow['number']} has no target order; pass order_reference")
    order = _order_row(conn, reference)
    if int(order["customer_id"]) != int(flow["customer_id"]):
        raise ValidationError(
            f"order {order['reference']} belongs to {order['customer_code']}, "
            f"not flow customer {flow['customer_code']}"
        )
    if order["status"] not in ("draft", "confirmed", "picking"):
        raise StateError(
            f"order {order['reference']} is {order['status']} and cannot take cross-dock units"
        )
    line = conn.execute(
        "SELECT ol.*, p.sku FROM order_lines ol "
        "JOIN products p ON p.id = ol.product_id "
        "WHERE ol.order_id = ? AND ol.product_id = ?",
        (int(order["id"]), int(flow["product_id"])),
    ).fetchone()
    if line is None:
        raise ValidationError(
            f"order {order['reference']} has no line for {flow['sku']}; "
            "add the line before allocating cross-dock units"
        )
    reserved = conn.execute(
        "SELECT COALESCE(SUM(qty_units), 0) AS qty FROM allocations "
        "WHERE order_line_id = ? AND status = 'reserved'",
        (int(line["id"]),),
    ).fetchone()
    short = int(line["qty_ordered"]) - int(line["qty_picked"]) - int(reserved["qty"])
    if short <= 0:
        raise ConflictError(
            f"order {order['reference']} line {flow['sku']} is already fully "
            "reserved; nothing for cross-dock to top up"
        )
    return order, line, short


def allocate_flow(
    conn: sqlite3.Connection,
    *,
    number: str,
    order_reference: str | None = None,
    qty: int | None = None,
    override_credit: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Reserve staged units for an outbound order line.

    Defaults to the flow's target order and to as many units as the
    line is short. A draft order is confirmed (partially) under the
    credit guard; confirmed/picking orders are topped up.
    """
    require_crossdock_schema(conn)
    if not isinstance(override_credit, bool):
        raise ValidationError(f"override_credit must be true or false, got {override_credit!r}")
    with db.transaction(conn):
        flow = flow_row(conn, number)
        if flow["status"] not in ("staged", "exception"):
            raise StateError(
                f"flow {flow['number']} is {flow['status']}; stage units before allocating"
            )
        available = int(flow["staged_qty"]) - int(flow["allocated_qty"]) - int(flow["diverted_qty"])
        if available <= 0:
            raise StateError(f"flow {flow['number']} has no unallocated staged units")
        order, line, short = _target_order_line(conn, flow, order_reference)
        amount = min(available, short) if qty is None else require_positive_int(qty, field="qty")
        if amount > available:
            raise ConflictError(
                f"flow {flow['number']} has {available} unallocated staged units; "
                f"cannot allocate {amount}"
            )
        if amount > short:
            raise ConflictError(
                f"order {order['reference']} line {flow['sku']} is short {short} "
                f"units; cannot allocate {amount}"
            )
        credit_overridden = False
        if order["status"] == "draft":
            if order["customer_status"] != "active":
                raise StateError(
                    f"customer {order['customer_code']} is {order['customer_status']}; "
                    "only active customers can confirm orders"
                )
            credit_overridden = _check_credit(conn, order, override_credit=override_credit)
        lane = lane_row(conn, str(flow["lane_code"]))
        cursor = conn.execute(
            "INSERT INTO allocations (order_line_id, lot_id, location_id, qty_units, "
            "status, created_at) VALUES (?, ?, ?, ?, 'reserved', ?)",
            (int(line["id"]), int(flow["lot_id"]), int(lane["location_id"]), amount, now_ts()),
        )
        allocation_id = int(cursor.lastrowid or 0)
        guarded = conn.execute(
            "UPDATE stock SET reserved_units = reserved_units + ?, updated_at = ? "
            "WHERE lot_id = ? AND location_id = ? AND qty_units - reserved_units >= ?",
            (amount, now_ts(), int(flow["lot_id"]), int(lane["location_id"]), amount),
        )
        if guarded.rowcount == 0:
            raise ConflictError(
                f"staged stock for flow {flow['number']} was reserved concurrently; "
                "re-check the lane and retry"
            )
        conn.execute(
            "INSERT INTO crossdock_flow_allocations (flow_id, allocation_id, "
            "order_id, qty_units, created_at) VALUES (?, ?, ?, ?, ?)",
            (int(flow["id"]), allocation_id, int(order["id"]), amount, now_ts()),
        )
        conn.execute(
            "UPDATE crossdock_flows SET allocated_qty = allocated_qty + ?, "
            "order_id = COALESCE(order_id, ?) WHERE id = ?",
            (amount, int(order["id"]), int(flow["id"])),
        )
        if order["status"] == "draft":
            conn.execute("UPDATE orders SET status = 'confirmed' WHERE id = ?", (int(order["id"]),))
            _order_audit(
                conn,
                actor,
                "confirm_partial",
                str(order["reference"]),
                {"crossdock_flow": str(flow["number"]), "credit_override": credit_overridden},
            )
        _audit(
            conn,
            actor,
            "allocate",
            str(flow["number"]),
            {"order": str(order["reference"]), "qty": amount, "allocation_id": allocation_id},
        )
    result = get_flow(conn, number)
    result["allocated_now"] = amount
    return result


# Diversion, exception holds, and cancellation live in
# crossdock_exceptions; dispatch lives in crossdock_shipping. Both
# are re-exported here so existing imports through this module (and
# through frostline.crossdock) keep working.
from frostline.crossdock_exceptions import (  # noqa: E402
    cancel_flow,
    divert_flow,
    report_exception,
    resolve_exception,
)
from frostline.crossdock_shipping import dispatch_flow  # noqa: E402

__all__ = [
    "allocate_flow",
    "cancel_flow",
    "dispatch_flow",
    "divert_flow",
    "report_exception",
    "resolve_exception",
]
