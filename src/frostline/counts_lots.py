"""Lot and location resolution for cycle counts and related work.

Split from :mod:`frostline.counts_common` for size. A lot code is
unique per product, not globally, so operators may identify a lot by
its numeric id, by a bare lot code when that code is unambiguous, or
by the fully qualified ``CUSTOMER:SKU:LOT`` form. Ambiguity is an
error that names the candidates instead of a silent guess.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_all, fetch_one
from frostline.errors import ConflictError, NotFoundError
from frostline.validation import require_code

LOT_SELECT = """
SELECT lots.*, products.sku AS sku, products.name AS product_name,
       products.unit AS unit, customers.code AS customer_code,
       customers.name AS customer_name
FROM lots
JOIN products ON products.id = lots.product_id
JOIN customers ON customers.id = products.customer_id
"""


def resolve_location(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    """Fetch a location by operator code (any case) or raise NotFound."""
    normalized = require_code(code, field="location code")
    row = fetch_one(conn, "SELECT * FROM locations WHERE code = ?", (normalized,))
    if row is None:
        raise NotFoundError("location", normalized)
    return row


def resolve_lot(conn: sqlite3.Connection, reference: str | int) -> sqlite3.Row:
    """Fetch a lot by id, unambiguous lot code, or CUSTOMER:SKU:LOT."""
    if isinstance(reference, int):
        by_id = fetch_one(conn, f"{LOT_SELECT} WHERE lots.id = ?", (reference,))
        if by_id is None:
            raise NotFoundError("lot", reference)
        return by_id
    text = reference.strip()
    if not text:
        raise NotFoundError("lot", reference)
    if ":" in text:
        parts = text.split(":")
        if len(parts) != 3:
            raise ConflictError(
                f"lot reference {reference!r} must be an id, a lot code, or CUSTOMER:SKU:LOT"
            )
        customer_code = require_code(parts[0], field="customer code")
        sku = require_code(parts[1], field="sku")
        lot_code = require_code(parts[2], field="lot code")
        qualified = fetch_one(
            conn,
            f"{LOT_SELECT} WHERE customers.code = ? AND products.sku = ? AND lots.lot_code = ?",
            (customer_code, sku, lot_code),
        )
        if qualified is None:
            raise NotFoundError("lot", text.upper())
        return qualified
    if text.isdigit():
        numeric = fetch_one(conn, f"{LOT_SELECT} WHERE lots.id = ?", (int(text),))
        if numeric is not None:
            return numeric
    lot_code = require_code(text, field="lot code")
    rows = fetch_all(conn, f"{LOT_SELECT} WHERE lots.lot_code = ? ORDER BY lots.id", (lot_code,))
    if not rows:
        raise NotFoundError("lot", lot_code)
    if len(rows) > 1:
        candidates = ", ".join(
            f"{row['customer_code']}:{row['sku']}:{row['lot_code']} (id {row['id']})"
            for row in rows
        )
        raise ConflictError(f"lot code {lot_code} is ambiguous; use CUSTOMER:SKU:LOT: {candidates}")
    return rows[0]


def lot_label(lot: sqlite3.Row) -> str:
    return f"{lot['customer_code']}:{lot['sku']}:{lot['lot_code']}"


def audit_lot(
    conn: sqlite3.Connection,
    *,
    actor: str | None,
    action: str,
    lot: sqlite3.Row,
    detail: dict[str, Any],
) -> None:
    audit.record(conn, actor, action, "lot", int(lot["id"]), {"lot": lot_label(lot), **detail})
