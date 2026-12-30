"""Shared receiving concepts: lookups, summaries, and validation.

A receipt is the warehouse's record of one inbound delivery for one
customer. It moves through a strict lifecycle::

    expected -> arrived -> receiving -> completed
        \\__________|___________|____> cancelled (only before any units land)

Booking and lifecycle transitions live in
:mod:`frostline.receiving_booking`; unloading and putaway live in
:mod:`frostline.receiving_putaway`; read-only views live in
:mod:`frostline.receiving_reports`. This module holds what they share.

Two design rules run through all of them:

- Damaged units never share a lot with good units, because lot status
  is per-lot: quarantining the lot would quarantine the good stock
  with it. Damaged units land in a sibling lot whose code is the
  line's lot code plus ``-DMG``, with status ``quarantine``.
- Cancelling is forbidden once any unit has been received or reported
  damaged. By then stock may be reserved or shipped, and silently
  reversing it would corrupt allocations; the operator completes the
  receipt (short-closed if needed) and handles the physical goods
  through inventory adjustment or return instead.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.timeutil import parse_date, today_utc
from frostline.validation import require_code, require_positive_int

RECEIPT_STATUSES = ("expected", "arrived", "receiving", "completed", "cancelled")

# Which chamber kinds may hold a product is stated by the operator
# on the product itself and enforced at putaway; there is no built-in
# temperature-class table here.
GOOD_LOCATION_KINDS = ("pallet", "shelf", "bulk")
DAMAGED_LOT_SUFFIX = "-DMG"
# Lot codes are capped below the generic code limit so the damaged
# sibling code (lot code + suffix) always fits the same limit.
MAX_LOT_CODE_LENGTH = 60


@dataclass(frozen=True, slots=True)
class ReceiptLineInput:
    """One expected line on a receipt: a product, a lot, a quantity."""

    sku: str
    lot_code: str
    expected_qty: int
    expiry_date: str = ""


def receipt_row(conn: sqlite3.Connection, reference: str) -> sqlite3.Row:
    """Fetch a receipt by reference (any case) or raise NotFoundError."""
    normalized = require_code(reference, field="reference")
    row: sqlite3.Row | None = conn.execute(
        "SELECT r.*, c.code AS customer_code, c.name AS customer_name "
        "FROM receipts r JOIN customers c ON c.id = r.customer_id "
        "WHERE r.reference = ?",
        (normalized,),
    ).fetchone()
    if row is None:
        raise NotFoundError("receipt", normalized)
    return row


def line_row(conn: sqlite3.Connection, receipt_id: int, line_id: int) -> sqlite3.Row:
    """Fetch one receipt line with its product, scoped to the receipt."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT rl.*, p.sku AS sku, p.name AS product_name, p.temp_class AS temp_class, "
        "p.allowed_chamber_kinds AS allowed_chamber_kinds, "
        "p.unit AS unit, loc.code AS location_code "
        "FROM receipt_lines rl "
        "JOIN products p ON p.id = rl.product_id "
        "LEFT JOIN locations loc ON loc.id = rl.location_id "
        "WHERE rl.id = ? AND rl.receipt_id = ?",
        (line_id, receipt_id),
    ).fetchone()
    if row is None:
        raise NotFoundError("receipt line", line_id)
    return row


def get_receipt(conn: sqlite3.Connection, *, reference: str) -> dict[str, Any]:
    """Full summary of one receipt by reference."""
    return receipt_summary(conn, receipt_row(conn, reference))


def customer_row(conn: sqlite3.Connection, customer_code: str) -> sqlite3.Row:
    normalized = require_code(customer_code, field="customer")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM customers WHERE code = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("customer", normalized)
    return row


def product_row(conn: sqlite3.Connection, customer: sqlite3.Row, sku: str) -> sqlite3.Row:
    """A customer's product by SKU, with a helpful error for wrong owners."""
    normalized = require_code(sku, field="sku")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM products WHERE customer_id = ? AND sku = ?",
        (int(customer["id"]), normalized),
    ).fetchone()
    if row is not None:
        return row
    other = conn.execute(
        "SELECT c.code AS customer_code FROM products p "
        "JOIN customers c ON c.id = p.customer_id WHERE p.sku = ? LIMIT 1",
        (normalized,),
    ).fetchone()
    if other is not None:
        raise ValidationError(
            f"product {normalized} belongs to customer {other['customer_code']}, "
            f"not {customer['code']}; check the SKU or the receipt customer"
        )
    raise NotFoundError("product", normalized)


def validate_expiry(expiry_date: str, *, allow_expired: bool) -> str:
    """Normalize an expiry date, rejecting past dates unless allowed."""
    if not expiry_date.strip():
        return ""
    parsed = parse_date(expiry_date, field="expiry_date")
    if parsed < today_utc() and not allow_expired:
        raise ValidationError(
            f"expiry_date {parsed.isoformat()} is already in the past; "
            "pass allow_expired to book short-dated or expired goods deliberately"
        )
    return parsed.isoformat()


def insert_line(
    conn: sqlite3.Connection,
    receipt: sqlite3.Row,
    customer: sqlite3.Row,
    line: ReceiptLineInput,
    *,
    allow_expired: bool,
) -> int:
    """Validate and insert one expected line; returns the line id."""
    product = product_row(conn, customer, line.sku)
    if product["status"] != "active":
        raise StateError(f"product {product['sku']} is {product['status']} and cannot be received")
    lot_code = require_code(line.lot_code, field="lot_code")
    if len(lot_code) > MAX_LOT_CODE_LENGTH:
        raise ValidationError(
            f"lot_code must be at most {MAX_LOT_CODE_LENGTH} characters so the "
            f"damaged sibling code ({DAMAGED_LOT_SUFFIX} suffix) still fits"
        )
    expected = require_positive_int(line.expected_qty, field="expected_qty")
    expiry = validate_expiry(line.expiry_date, allow_expired=allow_expired)
    duplicate = conn.execute(
        "SELECT id FROM receipt_lines WHERE receipt_id = ? AND product_id = ? AND lot_code = ?",
        (int(receipt["id"]), int(product["id"]), lot_code),
    ).fetchone()
    if duplicate is not None:
        raise ConflictError(
            f"receipt {receipt['reference']} already has a line for "
            f"{product['sku']} lot {lot_code}; combine the quantities on one line"
        )
    cursor = conn.execute(
        "INSERT INTO receipt_lines (receipt_id, product_id, lot_code, expiry_date, "
        "expected_qty) VALUES (?, ?, ?, ?, ?)",
        (int(receipt["id"]), int(product["id"]), lot_code, expiry, expected),
    )
    return int(cursor.lastrowid or 0)


def require_status(receipt: sqlite3.Row, allowed: tuple[str, ...], action: str) -> None:
    """Guard a lifecycle transition with an operator-friendly error."""
    if receipt["status"] not in allowed:
        raise StateError(
            f"cannot {action} receipt {receipt['reference']} while it is "
            f"{receipt['status']} (must be {' or '.join(allowed)})"
        )


from frostline.receiving_summaries import _line_rows as _line_rows  # noqa: E402, PLC0414
from frostline.receiving_summaries import line_summary as line_summary  # noqa: E402, PLC0414
from frostline.receiving_summaries import receipt_summary as receipt_summary  # noqa: E402, PLC0414
