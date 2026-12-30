"""Lots: expiry-dated batches of a product, registered and looked up.

A lot is registered once (usually at receiving) and then accumulates
stock positions as deliveries arrive. Listing, detail, and the
guarded status lifecycle live in
:mod:`frostline.inventory_lot_status` and are re-exported here.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any, TypedDict

from frostline import db as db_module
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.inventory_common import (
    lot_dict,
    lot_row,
    product_label,
    product_row,
    record_lot_audit,
)
from frostline.timeutil import normalize_ts, now_ts, parse_date
from frostline.validation import require_choice, require_code

if TYPE_CHECKING:
    from typing_extensions import Unpack


def _clean_expiry(expiry_date: str) -> str:
    if not expiry_date.strip():
        return ""
    return parse_date(expiry_date, field="expiry date").isoformat()


def _clean_received(received_at: str) -> str:
    if not received_at.strip():
        return ""
    return normalize_ts(received_at, field="received at")


def _lot_row_for(conn: sqlite3.Connection, product_id: int, clean_code: str) -> sqlite3.Row | None:
    """The lot row for a product + lot code pair, if registered."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM lots WHERE product_id = ? AND lot_code = ?",
        (product_id, clean_code),
    ).fetchone()
    return row


def _check_expiry_after_receipt(expiry: str, received: str) -> None:
    if expiry and received and expiry < received[:10]:
        raise ValidationError(
            f"expiry date {expiry} is before the received date {received[:10]}; "
            "check for a transposed date"
        )


def _lot_identity(
    conn: sqlite3.Connection, customer_code: str, sku: str, lot_code: str
) -> tuple[sqlite3.Row, str]:
    """Resolve the product and cleaned lot code a registration names."""
    return product_row(conn, customer_code, sku), require_code(lot_code, field="lot code")


class _LotRequired(TypedDict):
    customer_code: str
    sku: str
    lot_code: str


class LotKwargs(_LotRequired, total=False):
    expiry_date: str
    received_at: str
    status: str
    actor: str | None


def create_lot(conn: sqlite3.Connection, **kwargs: Unpack[LotKwargs]) -> dict[str, Any]:
    """Register a new lot for a product. Lot codes are unique per product."""
    product, clean_code = _lot_identity(
        conn, kwargs["customer_code"], kwargs["sku"], kwargs["lot_code"]
    )
    if product["status"] != "active":
        raise StateError(
            f"product {product_label(conn, int(product['id']))} is "
            f"{product['status']}; new lots cannot be registered for it"
        )
    clean_status = require_choice(
        kwargs.get("status", "available"), ("available", "quarantine"), field="lot status"
    )
    expiry = _clean_expiry(kwargs.get("expiry_date", ""))
    received = _clean_received(kwargs.get("received_at", "")) or now_ts()
    actor = kwargs.get("actor")
    _check_expiry_after_receipt(expiry, received)
    existing = _lot_row_for(conn, int(product["id"]), clean_code)
    if existing is not None:
        raise ConflictError(
            f"lot {clean_code} already exists for "
            f"{product_label(conn, int(product['id']))} (lot id {existing['id']}); "
            "use get-or-create if this is the same delivery"
        )
    with db_module.transaction(conn):
        cursor = conn.execute(
            "INSERT INTO lots (product_id, lot_code, expiry_date, received_at, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (product["id"], clean_code, expiry, received, clean_status, now_ts()),
        )
        lot_id = int(cursor.lastrowid or 0)
        record_lot_audit(
            conn,
            actor,
            "lot.create",
            lot_id,
            {
                "product": product_label(conn, int(product["id"])),
                "lot_code": clean_code,
                "expiry_date": expiry,
                "status": clean_status,
            },
        )
    return lot_dict(conn, lot_row(conn, lot_id))


def get_or_create_lot(conn: sqlite3.Connection, **kwargs: Unpack[LotKwargs]) -> dict[str, Any]:
    """Return the lot for a product and code, creating it if absent.

    Receiving the same lot across several deliveries is normal; a
    conflicting expiry date for an existing lot is not, and is refused
    rather than silently overwriting the date FEFO picking relies on.
    """
    product, clean_code = _lot_identity(
        conn, kwargs["customer_code"], kwargs["sku"], kwargs["lot_code"]
    )
    existing = _lot_row_for(conn, int(product["id"]), clean_code)
    if existing is None:
        kwargs["lot_code"] = clean_code
        return create_lot(conn, **kwargs)
    expiry = _clean_expiry(kwargs.get("expiry_date", ""))
    actor = kwargs.get("actor")
    if expiry and existing["expiry_date"] and expiry != existing["expiry_date"]:
        raise ConflictError(
            f"lot {clean_code} for {product_label(conn, int(product['id']))} already "
            f"has expiry date {existing['expiry_date']}, not {expiry}; correct the "
            "delivery paperwork or register a different lot code"
        )
    if expiry and not existing["expiry_date"]:
        with db_module.transaction(conn):
            conn.execute("UPDATE lots SET expiry_date = ? WHERE id = ?", (expiry, existing["id"]))
            record_lot_audit(
                conn,
                actor,
                "lot.expiry_set",
                int(existing["id"]),
                {"lot_code": clean_code, "expiry_date": expiry},
            )
        existing = lot_row(conn, int(existing["id"]))
    return lot_dict(conn, existing)


def find_lot(
    conn: sqlite3.Connection, *, customer_code: str, sku: str, lot_code: str
) -> dict[str, Any]:
    """Look a lot up by product and lot code, any case."""
    product = product_row(conn, customer_code, sku)
    clean_code = require_code(lot_code, field="lot code")
    row = _lot_row_for(conn, int(product["id"]), clean_code)
    if row is None:
        raise NotFoundError("lot", f"{product_label(conn, int(product['id']))} lot {clean_code}")
    return lot_dict(conn, row)


def get_lot(conn: sqlite3.Connection, *, lot_id: int) -> dict[str, Any]:
    return lot_dict(conn, lot_row(conn, lot_id))


from frostline.inventory_lot_status import (  # noqa: E402
    _LOT_TRANSITIONS,  # noqa: F401
    _require_releasable,  # noqa: F401
    list_lots,
    lot_detail,
    set_lot_status,
)

__all__ = [
    "LotKwargs",
    "create_lot",
    "find_lot",
    "get_lot",
    "get_or_create_lot",
    "list_lots",
    "lot_detail",
    "set_lot_status",
]
