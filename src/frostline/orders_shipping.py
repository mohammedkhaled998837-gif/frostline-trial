"""Packing, shipping, delivery, and cancellation of orders.

Split from :mod:`frostline.orders_fulfilment` (picking) at the point
where picked units stop being individually handled and the pallet as
a whole moves. Movement sign conventions live in
:mod:`frostline.orders_common`: ``ship`` rows carry no locations
(units left their slot at pick time) and cancel-after-pick writes
positive ``return`` rows back into the allocation locations.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.inventory_common import record_movement
from frostline.orders_common import (
    _allocations,
    _lines,
    _order_dict,
    _order_row,
    _require_status,
)
from frostline.timeutil import normalize_ts, now_ts
from frostline.validation import optional_text

_audit = audit.entity_recorder("order", "order")


def pack_order(
    conn: sqlite3.Connection,
    reference: str,
    *,
    allow_short: bool = False,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Pack a fully picked order, or short-close it with a note.

    Lines still holding reserved units block packing either way: those
    units are expected on the pallet. Short lines (picked less than
    ordered, nothing reserved) need ``allow_short`` and a note saying
    why, which is appended to the order note.
    """
    pack_note = optional_text(note, field="note")
    # State checks inside the transaction, so a concurrent cancel or
    # ship cannot commit between the check and the status write.
    with db.transaction(conn):
        order = _order_row(conn, reference)
        _require_status(order, ("confirmed", "picking"), "pack")
        detail = _order_dict(conn, order)
        still_reserved = [line for line in detail["lines"] if line["qty_reserved"] > 0]
        if still_reserved:
            skus = ", ".join(str(line["sku"]) for line in still_reserved)
            raise StateError(
                f"order {order['reference']} still has reserved units unpicked for: {skus}"
            )
        short = [line for line in detail["lines"] if line["qty_short"] > 0]
        if short and not allow_short:
            summary = ", ".join(f"{line['sku']} short {line['qty_short']}" for line in short)
            raise StateError(
                f"order {order['reference']} is short ({summary}); "
                "pack with allow_short and a note to short-close it"
            )
        if short and not pack_note:
            raise ValidationError("short-closing an order needs a note explaining why")
        if short:
            combined = (
                f"{order['note']} [short-closed: {pack_note}]".strip()
                if order["note"]
                else f"[short-closed: {pack_note}]"
            )
            conn.execute(
                "UPDATE orders SET status = 'packed', note = ? WHERE id = ?",
                (combined, order["id"]),
            )
        else:
            conn.execute("UPDATE orders SET status = 'packed' WHERE id = ?", (order["id"],))
        _audit(
            conn,
            actor,
            "pack",
            order["reference"],
            {
                "short_lines": [
                    {"sku": line["sku"], "qty_short": line["qty_short"]} for line in short
                ],
                "note": pack_note,
            },
        )
    return _order_dict(conn, _order_row(conn, reference))


def ship_order(
    conn: sqlite3.Connection,
    reference: str,
    *,
    carrier: str | None = None,
    tracking: str | None = None,
    shipped_at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Ship a packed order: allocations ship, quantities are final.

    The shipped day decides which invoice prices the shipping fee, so
    a future day is refused and so is a day inside a period this
    customer was already invoiced for: that invoice is priced, and
    no later invoice would ever pick the fee up. An older day in a
    period not yet invoiced is fine; its invoice prices the fee.
    """
    when = normalize_ts(shipped_at, field="shipped time") if shipped_at else now_ts()
    with db.transaction(conn):
        order = _order_row(conn, reference)
        _require_status(order, ("packed",), "ship")
        if when > now_ts():
            raise ValidationError(
                f"shipped time {when} is in the future; ship the order when it actually leaves"
            )
        billed = conn.execute(
            "SELECT number, period_start, period_end FROM invoices "
            "WHERE customer_id = ? AND status != 'void' "
            "AND period_start != '' AND period_start <= ? AND period_end >= ? "
            "ORDER BY id LIMIT 1",
            (int(order["customer_id"]), when[:10], when[:10]),
        ).fetchone()
        if billed is not None:
            raise ConflictError(
                f"order {order['reference']} cannot ship on {when[:10]}: "
                f"invoice {billed['number']} already covers "
                f"{billed['period_start']} to {billed['period_end']} for customer "
                f"{order['customer_code']}, so the shipping fee would never be "
                f"billed; ship on a day outside that period, or void invoice "
                f"{billed['number']} and bill the period again"
            )
        for allocation in _allocations(conn, int(order["id"])):
            if allocation["status"] != "picked":
                continue
            conn.execute(
                "UPDATE allocations SET status = 'shipped' WHERE id = ?",
                (allocation["id"],),
            )
            record_movement(
                conn,
                kind="ship",
                lot_id=int(allocation["lot_id"]),
                qty_units=-int(allocation["qty_units"]),
                from_location_id=None,
                to_location_id=None,
                reference=str(order["reference"]),
                actor=actor,
                note="staging to carrier",
            )
        for line in _lines(conn, int(order["id"])):
            conn.execute(
                "UPDATE order_lines SET qty_shipped = qty_picked WHERE id = ?",
                (line["id"],),
            )
        conn.execute(
            "UPDATE orders SET status = 'shipped', shipped_at = ?, "
            "carrier = CASE WHEN ? != '' THEN ? ELSE carrier END, "
            "tracking = CASE WHEN ? != '' THEN ? ELSE tracking END "
            "WHERE id = ?",
            (
                when,
                optional_text(carrier, field="carrier", max_length=100),
                optional_text(carrier, field="carrier", max_length=100),
                optional_text(tracking, field="tracking", max_length=100),
                optional_text(tracking, field="tracking", max_length=100),
                order["id"],
            ),
        )
        _audit(
            conn,
            actor,
            "ship",
            order["reference"],
            {"shipped_at": when, "tracking": tracking or ""},
        )
    return _order_dict(conn, _order_row(conn, reference))


def deliver_order(
    conn: sqlite3.Connection, reference: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Mark a shipped order delivered; this is terminal."""
    with db.transaction(conn):
        order = _order_row(conn, reference)
        _require_status(order, ("shipped",), "deliver")
        conn.execute("UPDATE orders SET status = 'delivered' WHERE id = ?", (order["id"],))
        _audit(conn, actor, "deliver", order["reference"])
    return _order_dict(conn, _order_row(conn, reference))


# Cancellation lives in orders_shipping_cancel (split for size),
# which imports only from the shared orders_common helpers, so this
# re-export creates no cycle; it stays at the bottom so the forward
# pack/ship/deliver definitions above load first.
from frostline.orders_shipping_cancel import _CANCELLABLE  # noqa: E402,F401
from frostline.orders_shipping_cancel import cancel_order as cancel_order  # noqa: E402, PLC0414
