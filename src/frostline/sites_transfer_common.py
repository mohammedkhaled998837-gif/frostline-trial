"""Guards and lookups shared by transfer creation, dispatch, arrival.

Creating/dispatching lives in :mod:`frostline.sites_transfers` and
arrivals in :mod:`frostline.sites_arrivals`; both re-check the same
rules because state changes between the steps — only available,
unexpired lots move, reserved units never move, quarantine/dock
stock is not transferable, and destination temperature/capacity are
checked at creation, dispatch, and arrival.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.errors import InsufficientStockError, NotFoundError, StateError
from frostline.inventory_common import (
    ensure_capacity,
    ensure_location_writable,
    ensure_temperature_compatible,
    location_row,
    product_label,
    product_row,
    stock_row,
)
from frostline.numbering import next_document_number
from frostline.timeutil import today_utc
from frostline.validation import require_code


def location_at_site(
    conn: sqlite3.Connection, code: str, site: sqlite3.Row, *, role: str
) -> sqlite3.Row:
    location = location_row(conn, code)
    chamber = conn.execute(
        "SELECT site_id FROM chambers WHERE id = ?", (location["chamber_id"],)
    ).fetchone()
    if chamber is None or chamber["site_id"] != int(site["id"]):
        raise StateError(
            f"{role} location {location['code']} is not at site {site['code']}; "
            "assign its chamber to the site first"
        )
    return location


def location_by_id(conn: sqlite3.Connection, location_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT code FROM locations WHERE id = ?", (location_id,)).fetchone()
    if row is None:
        raise NotFoundError("location", location_id)
    return location_row(conn, str(row["code"]))


def resolve_lot(conn: sqlite3.Connection, raw: dict[str, Any]) -> sqlite3.Row:
    product = product_row(conn, str(raw.get("customer_code", "")), str(raw.get("sku", "")))
    lot_code = require_code(str(raw.get("lot_code", "")), field="lot code")
    row = conn.execute(
        "SELECT * FROM lots WHERE product_id = ? AND lot_code = ?", (product["id"], lot_code)
    ).fetchone()
    if row is None:
        raise NotFoundError("lot", f"{raw.get('customer_code')}:{raw.get('sku')}:{lot_code}")
    return row  # type: ignore[no-any-return]


def check_lot(lot: sqlite3.Row) -> None:
    if lot["status"] != "available":
        raise StateError(
            f"lot {lot['lot_code']} is {lot['status']}; only available lots can transfer"
        )
    expiry = str(lot["expiry_date"])
    if expiry and expiry < today_utc().isoformat():
        raise StateError(f"lot {lot['lot_code']} expired on {expiry}; it does not transfer")


def check_source(
    conn: sqlite3.Connection, lot: sqlite3.Row, location: sqlite3.Row, qty: int
) -> None:
    if location["kind"] in ("quarantine", "dock"):
        raise StateError(
            f"location {location['code']} is a {location['kind']} location; "
            "its stock is not transferable"
        )
    ensure_location_writable(location)
    position = stock_row(conn, int(lot["id"]), int(location["id"]))
    on_hand = int(position["qty_units"]) if position is not None else 0
    reserved = int(position["reserved_units"]) if position is not None else 0
    if on_hand - reserved < qty:
        raise InsufficientStockError(
            f"{product_label(conn, int(lot['product_id']))} lot {lot['lot_code']} "
            f"at {location['code']}",
            qty,
            on_hand - reserved,
        )


def check_destination(
    conn: sqlite3.Connection, lot: sqlite3.Row, location: sqlite3.Row, qty: int
) -> None:
    ensure_location_writable(location)
    ensure_temperature_compatible(conn, lot, location)
    ensure_capacity(conn, location, qty)


audit_transfer = audit.entity_recorder("site_transfer", "site_transfer")


def next_reference(conn: sqlite3.Connection) -> str:
    """Next ``TRF-YYYY-NNNN``, reconciled against numbers already issued."""
    return next_document_number(conn, prefix="TRF", table="site_transfers", column="reference")
