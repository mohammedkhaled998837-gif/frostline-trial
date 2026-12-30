"""Putaway primitives: location checks, lots, stock, movements.

Split from ``receiving_putaway`` for size; that module re-exports
these helpers so existing imports keep working. A storage location
must be active, of a kind that may take the goods, in a chamber of a
kind the operator stated for the product, with free capacity. Lots
are expiry-dated: a lot code means one expiry date, damaged units
live in a quarantined sibling lot, and a depleted lot revives when
good units arrive against it again.
"""

from __future__ import annotations

import sqlite3

from frostline.catalog_temperature import parse_allowed_chamber_kinds
from frostline.errors import (
    CapacityError,
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.inventory_common import record_movement
from frostline.receiving_core import GOOD_LOCATION_KINDS
from frostline.timeutil import now_ts
from frostline.validation import require_code


def _location_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    normalized = require_code(code, field="location")
    row: sqlite3.Row | None = conn.execute(
        "SELECT l.*, c.code AS chamber_code, c.kind AS chamber_kind, "
        "c.status AS chamber_status FROM locations l "
        "JOIN chambers c ON c.id = l.chamber_id WHERE l.code = ?",
        (normalized,),
    ).fetchone()
    if row is None:
        raise NotFoundError("location", normalized)
    return row


def _check_location(
    conn: sqlite3.Connection,
    location: sqlite3.Row,
    *,
    sku: str,
    temp_class: str,
    allowed_chamber_kinds: object,
    qty: int,
    damaged: bool,
) -> None:
    """Enforce location status, kind, stated chamber kinds, capacity.

    A capacity of 0 means the location is unrated and unlimited (bulk
    floor space, for example); rated locations must have room. Good
    units need the product's operator-stated allowed chamber kinds;
    damaged units going to quarantine are never blocked by unstated
    kinds, because suspect goods must be isolatable anywhere.
    """
    if location["status"] != "active":
        raise StateError(
            f"location {location['code']} is {location['status']} and cannot take stock"
        )
    if location["chamber_status"] != "active":
        raise StateError(
            f"chamber {location['chamber_code']} is {location['chamber_status']} "
            f"so location {location['code']} cannot take stock"
        )
    if damaged and location["kind"] != "quarantine":
        raise ValidationError(
            f"damaged units must go to a quarantine location; "
            f"{location['code']} is a {location['kind']} location"
        )
    if not damaged and location["kind"] not in GOOD_LOCATION_KINDS:
        raise ValidationError(
            f"good units cannot be put away in {location['code']} "
            f"({location['kind']} location); use a pallet, shelf, or bulk location"
        )
    allowed_chambers = parse_allowed_chamber_kinds(allowed_chamber_kinds)
    if not damaged and not allowed_chambers:
        raise ValidationError(
            f"product {sku} has no operator-stated allowed chamber kinds; "
            "state them on the product (from the product specification) "
            "before putaway"
        )
    if allowed_chambers and location["chamber_kind"] not in allowed_chambers:
        raise ValidationError(
            f"{temp_class} goods cannot be stored in {location['chamber_kind']} "
            f"chamber {location['chamber_code']} (location {location['code']}); "
            f"allowed chamber kinds stated for this product: "
            f"{', '.join(allowed_chambers)}"
        )
    capacity = int(location["capacity_units"])
    if capacity > 0:
        used_row = conn.execute(
            "SELECT COALESCE(SUM(qty_units), 0) AS used FROM stock WHERE location_id = ?",
            (int(location["id"]),),
        ).fetchone()
        free = capacity - int(used_row["used"])
        if qty > free:
            raise CapacityError(
                f"location {location['code']} holds {capacity} units with "
                f"{free} free; cannot put away {qty}"
            )


def _get_or_create_lot(
    conn: sqlite3.Connection,
    *,
    product_id: int,
    lot_code: str,
    expiry_date: str,
    damaged: bool,
) -> sqlite3.Row:
    existing: sqlite3.Row | None = conn.execute(
        "SELECT * FROM lots WHERE product_id = ? AND lot_code = ?",
        (product_id, lot_code),
    ).fetchone()
    if existing is None:
        cursor = conn.execute(
            "INSERT INTO lots (product_id, lot_code, expiry_date, received_at, status, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                product_id,
                lot_code,
                expiry_date,
                now_ts(),
                "quarantine" if damaged else "available",
                now_ts(),
            ),
        )
        created: sqlite3.Row | None = conn.execute(
            "SELECT * FROM lots WHERE id = ?", (int(cursor.lastrowid or 0),)
        ).fetchone()
        if created is None:  # pragma: no cover - just inserted above
            raise DatabaseError(f"lot {lot_code} vanished after insert")
        return created
    if existing["expiry_date"] and expiry_date and str(existing["expiry_date"]) != expiry_date:
        raise ConflictError(
            f"lot {lot_code} already exists with expiry {existing['expiry_date']}, "
            f"not {expiry_date}; a lot code must mean one expiry date"
        )
    status = str(existing["status"])
    if damaged and status != "quarantine":
        raise ConflictError(
            f"damaged lot {lot_code} exists with status {status}; "
            "resolve it before receiving more damaged units into it"
        )
    if not damaged and status not in ("available", "depleted"):
        raise StateError(
            f"lot {lot_code} is {status} and cannot receive good units; "
            "release or resolve the lot first"
        )
    updates: list[str] = []
    params: list[object] = []
    if not existing["expiry_date"] and expiry_date:
        updates.append("expiry_date = ?")
        params.append(expiry_date)
    if not existing["received_at"]:
        updates.append("received_at = ?")
        params.append(now_ts())
    if status == "depleted":
        updates.append("status = 'available'")
    if updates:
        params.append(int(existing["id"]))
        conn.execute(f"UPDATE lots SET {', '.join(updates)} WHERE id = ?", params)  # noqa: S608
        refreshed: sqlite3.Row | None = conn.execute(
            "SELECT * FROM lots WHERE id = ?", (int(existing["id"]),)
        ).fetchone()
        if refreshed is not None:
            existing = refreshed
    return existing


def _add_stock(conn: sqlite3.Connection, *, lot_id: int, location_id: int, qty: int) -> None:
    conn.execute(
        "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, updated_at) "
        "VALUES (?, ?, ?, 0, ?) "
        "ON CONFLICT(lot_id, location_id) DO UPDATE SET "
        "qty_units = qty_units + excluded.qty_units, updated_at = excluded.updated_at",
        (lot_id, location_id, qty, now_ts()),
    )


def _movement(
    conn: sqlite3.Connection,
    *,
    kind: str,
    lot_id: int,
    to_location_id: int,
    qty: int,
    reference: str,
    actor: str | None,
    note: str,
) -> None:
    record_movement(
        conn,
        kind=kind,
        lot_id=lot_id,
        qty_units=qty,
        from_location_id=None,
        to_location_id=to_location_id,
        reference=reference,
        actor=actor,
        note=note,
    )
