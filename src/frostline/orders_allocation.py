"""Order confirmation: credit guard and FEFO allocation.

Split from :mod:`frostline.orders` (creation and draft editing) at the
point where a draft starts promising physical stock. Confirming
allocates stock first-expired-first-out and reserves it. The default
confirm is all-or-nothing; ``confirm_partial`` reserves what exists
and reports the shortfall per line instead of failing. A customer
under an active credit or customer hold cannot confirm: both
registers' fences are consulted inside the confirm transaction,
before any stock is reserved.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import TYPE_CHECKING, Any, TypedDict

from frostline import audit, db
from frostline.credithold import refuse_if_on_credit_hold
from frostline.customerhold import refuse_if_customer_held
from frostline.errors import ConflictError, InsufficientStockError, StateError
from frostline.money import format_cents
from frostline.orders_common import _lines, _order_row, _require_status, get_order
from frostline.timeutil import now_ts, today_utc

if TYPE_CHECKING:
    from typing_extensions import Unpack

_audit = audit.entity_recorder("order", "order")


def unpaid_balance_cents(conn: sqlite3.Connection, customer_id: int) -> int:
    """Open invoice balance: issued/overdue totals minus payments."""
    row = conn.execute(
        "SELECT COALESCE(SUM(total_cents - paid_cents), 0) AS balance "
        "FROM invoices WHERE customer_id = ? AND status IN ('issued', 'overdue')",
        (customer_id,),
    ).fetchone()
    return int(row["balance"])


def _check_credit(conn: sqlite3.Connection, order: sqlite3.Row, *, override_credit: bool) -> bool:
    """Enforce the credit limit; return True if an override was used."""
    limit = int(order["credit_limit_cents"])
    if limit <= 0:
        return False
    balance = unpaid_balance_cents(conn, int(order["customer_id"]))
    if balance <= limit:
        return False
    if not override_credit:
        raise ConflictError(
            f"customer {order['customer_code']} owes {format_cents(balance)} on open "
            f"invoices, over the credit limit of {format_cents(limit)}; "
            "confirm with a credit override to proceed anyway"
        )
    return True


def _fefo_candidates(conn: sqlite3.Connection, product_id: int, as_of: date) -> list[sqlite3.Row]:
    """Available stock for a product, earliest expiry first.

    Lots with no expiry date sort last. Quarantined, damaged, expired,
    and depleted lots never allocate, nor do lots already past their
    expiry date, nor stock sitting in a blocked, quarantine, or dock
    location or in a chamber that is not active. A partially damaged
    lot keeps status ``available`` for its sound units, so the
    quarantined units are excluded by location kind, not lot status.
    """
    return list(
        conn.execute(
            "SELECT s.lot_id, s.location_id, "
            "s.qty_units - s.reserved_units AS available, "
            "l.lot_code, l.expiry_date "
            "FROM stock s "
            "JOIN lots l ON l.id = s.lot_id "
            "JOIN locations loc ON loc.id = s.location_id "
            "JOIN chambers ch ON ch.id = loc.chamber_id "
            "WHERE l.product_id = ? AND l.status = 'available' "
            "AND loc.status = 'active' AND ch.status = 'active' "
            "AND loc.kind NOT IN ('quarantine', 'dock') "
            "AND s.qty_units - s.reserved_units > 0 "
            "AND (l.expiry_date = '' OR l.expiry_date >= ?) "
            "ORDER BY CASE WHEN l.expiry_date = '' THEN 1 ELSE 0 END, "
            "l.expiry_date, l.received_at, l.id, s.location_id",
            (product_id, as_of.isoformat()),
        )
    )


def _allocate_line(
    conn: sqlite3.Connection,
    line: sqlite3.Row,
    *,
    as_of: date,
    allow_partial: bool,
) -> int:
    """Reserve FEFO stock for one line; return the shortfall (0 if full)."""
    wanted = int(line["qty_ordered"])
    candidates = _fefo_candidates(conn, int(line["product_id"]), as_of)
    available = sum(int(c["available"]) for c in candidates)
    if available < wanted and not allow_partial:
        raise InsufficientStockError(f"{line['sku']} ({line['product_name']})", wanted, available)
    remaining = wanted
    for candidate in candidates:
        if remaining <= 0:
            break
        take = min(remaining, int(candidate["available"]))
        conn.execute(
            "INSERT INTO allocations (order_line_id, lot_id, location_id, "
            "qty_units, status, created_at) VALUES (?, ?, ?, ?, 'reserved', ?)",
            (line["id"], candidate["lot_id"], candidate["location_id"], take, now_ts()),
        )
        # Guarded update: a concurrent confirm may have reserved these
        # units after the candidate list was read. Failing here rolls
        # the whole confirm back with a typed error instead of leaking
        # the schema CHECK constraint as an IntegrityError.
        cursor = conn.execute(
            "UPDATE stock SET reserved_units = reserved_units + ?, updated_at = ? "
            "WHERE lot_id = ? AND location_id = ? "
            "AND qty_units - reserved_units >= ?",
            (take, now_ts(), candidate["lot_id"], candidate["location_id"], take),
        )
        if cursor.rowcount == 0:
            raise InsufficientStockError(
                f"{line['sku']} ({line['product_name']})", wanted, available
            )
        remaining -= take
    return remaining


def _confirm(
    conn: sqlite3.Connection,
    reference: str,
    *,
    allow_partial: bool,
    override_credit: bool = False,
    as_of: date | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    order = _order_row(conn, reference)
    _require_status(order, ("draft",), "confirm")
    if order["customer_status"] != "active":
        raise StateError(
            f"customer {order['customer_code']} is {order['customer_status']}; "
            "only active customers can confirm orders"
        )
    lines = _lines(conn, int(order["id"]))
    if not lines:
        raise StateError(f"order {order['reference']} has no lines to confirm")
    credit_overridden = _check_credit(conn, order, override_credit=override_credit)
    effective_date = as_of or today_utc()
    shortfalls: list[dict[str, Any]] = []
    with db.transaction(conn):
        refuse_if_on_credit_hold(conn, str(order["customer_code"]))
        refuse_if_customer_held(conn, str(order["customer_code"]))
        for line in lines:
            short = _allocate_line(conn, line, as_of=effective_date, allow_partial=allow_partial)
            if short:
                shortfalls.append(
                    {
                        "sku": line["sku"],
                        "qty_ordered": int(line["qty_ordered"]),
                        "qty_allocated": int(line["qty_ordered"]) - short,
                        "qty_short": short,
                    }
                )
        conn.execute("UPDATE orders SET status = 'confirmed' WHERE id = ?", (order["id"],))
        _audit(
            conn,
            actor,
            "confirm_partial" if allow_partial else "confirm",
            order["reference"],
            {"shortfalls": shortfalls, "credit_override": credit_overridden},
        )
    result = get_order(conn, str(order["reference"]))
    result["shortfalls"] = shortfalls
    result["credit_override"] = credit_overridden
    return result


class ConfirmKwargs(TypedDict, total=False):
    override_credit: bool
    as_of: date | None
    actor: str | None


def confirm_order(
    conn: sqlite3.Connection, reference: str, **kwargs: Unpack[ConfirmKwargs]
) -> dict[str, Any]:
    """Confirm a draft, allocating every line FEFO or failing cleanly.

    All-or-nothing: if any line is short, no reservation from this
    confirm survives. ``as_of`` sets the date expiry is judged against
    (defaults to today, UTC).
    """
    return _confirm(conn, reference, allow_partial=False, **kwargs)


def confirm_partial(
    conn: sqlite3.Connection, reference: str, **kwargs: Unpack[ConfirmKwargs]
) -> dict[str, Any]:
    """Confirm a draft reserving what exists, reporting shortfalls.

    The order still becomes ``confirmed``; short lines show up in the
    returned ``shortfalls`` list and must be short-closed at pack time.
    """
    return _confirm(conn, reference, allow_partial=True, **kwargs)
