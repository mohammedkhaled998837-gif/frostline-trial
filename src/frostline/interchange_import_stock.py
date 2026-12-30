"""Lot and stock handlers for snapshot import.

Stock quantities are absolute, not additive: creating a stock row
writes an ``opening`` movement (reference ``SNAPSHOT-IMPORT``; a
restored balance is opening stock, not a delivery, so it is never
charged receiving fees) and updating one writes a signed ``adjust``
for the difference, so the
movement ledger always explains the balance after an import.
Reserved units are carried as state; reservations themselves are not
ledger rows. Placement obeys the putaway rules — temperature class,
location and chamber state, capacity including what is already
stored — and damaged or expired lots never return to available.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import _int, _lookup, _text, _timestamp
from frostline.inventory_common import ensure_temperature_compatible, location_row
from frostline.timeutil import normalize_ts, parse_date
from frostline.validation import require_choice, require_code, require_non_negative_int

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_lots(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        sku = require_code(_text(row, "sku"), field="sku")
        product_id = imp._product_id(customer_code, sku)
        lot_code = require_code(_text(row, "lot_code"), field="lot_code")
        expiry = _text(row, "expiry_date")
        if expiry:
            expiry = parse_date(expiry, field="expiry_date").isoformat()
        received = _text(row, "received_at")
        if received:
            received = normalize_ts(received, field="received_at")
        status = require_choice(
            _text(row, "status", default="available"),
            ("available", "quarantine", "damaged", "expired", "depleted"),
            field="status",
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM lots WHERE product_id = ? AND lot_code = ?",
            (product_id, lot_code),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        if existing is None:
            imp.conn.execute(
                "INSERT INTO lots (product_id, lot_code, expiry_date, received_at, "
                "status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (product_id, lot_code, expiry, received, status, _timestamp(row, "created_at")),
            )
            imp.counts["lots"]["created"] += 1
        elif imp.conflict("lots", f"{customer_code}/{sku}/{lot_code}") == "update":
            # Damaged and expired lots never quietly become
            # available again, through import or any other door.
            if (
                existing_row is not None
                and str(existing_row["status"]) in ("damaged", "expired")
                and status == "available"
            ):
                raise StateError(
                    f"lot {customer_code}/{sku}/{lot_code} is "
                    f"{existing_row['status']}; snapshot import cannot "
                    "return it to available"
                )
            imp.conn.execute(
                "UPDATE lots SET expiry_date = ?, received_at = ?, status = ? WHERE id = ?",
                (expiry, received, status, existing),
            )
            imp.counts["lots"]["updated"] += 1

    imp._each("lots", rows, handle)


def import_stock(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        sku = require_code(_text(row, "sku"), field="sku")
        lot_code = require_code(_text(row, "lot_code"), field="lot_code")
        location_code = require_code(_text(row, "location_code"), field="location_code")
        product_id = imp._product_id(customer_code, sku)
        lot_id = _lookup(
            imp.conn,
            "SELECT id FROM lots WHERE product_id = ? AND lot_code = ?",
            (product_id, lot_code),
        )
        if lot_id is None:
            raise NotFoundError("lot", f"{customer_code}/{sku}/{lot_code}")
        location_id = _lookup(imp.conn, "SELECT id FROM locations WHERE code = ?", (location_code,))
        if location_id is None:
            raise NotFoundError("location", location_code)
        qty = require_non_negative_int(_int(row, "qty_units"), field="qty_units")
        reserved = require_non_negative_int(_int(row, "reserved_units"), field="reserved_units")
        if reserved > qty:
            raise ValidationError(
                f"stock {lot_code} at {location_code}: reserved {reserved} exceeds quantity {qty}"
            )
        if qty > 0:
            # Imported stock obeys the same placement rules as a
            # putaway: temperature class, location/chamber state,
            # and capacity including what is already stored.
            location = location_row(imp.conn, location_code)
            if str(location["status"]) in ("blocked", "decommissioned"):
                raise StateError(
                    f"location {location_code} is {location['status']}; "
                    "snapshot stock cannot be placed there"
                )
            if str(location["chamber_status"]) == "decommissioned":
                raise StateError(
                    f"chamber {location['chamber_code']} is decommissioned; "
                    "snapshot stock cannot be placed there"
                )
            lot = imp.conn.execute("SELECT * FROM lots WHERE id = ?", (lot_id,)).fetchone()
            if lot is not None:
                ensure_temperature_compatible(imp.conn, lot, location)
            capacity = int(location["capacity_units"])
            if capacity > 0:
                others = int(
                    imp.conn.execute(
                        "SELECT COALESCE(SUM(qty_units), 0) FROM stock "
                        "WHERE location_id = ? AND lot_id != ?",
                        (location_id, lot_id),
                    ).fetchone()[0]
                )
                if others + qty > capacity:
                    raise StateError(
                        f"location {location_code} holds {others} of {capacity} "
                        f"units; snapshot quantity {qty} would exceed capacity"
                    )
        allocated = int(
            imp.conn.execute(
                "SELECT COALESCE(SUM(qty_units), 0) FROM allocations "
                "WHERE lot_id = ? AND location_id = ? AND status = 'reserved'",
                (lot_id, location_id),
            ).fetchone()[0]
        )
        if reserved < allocated:
            raise StateError(
                f"stock {lot_code} at {location_code}: {allocated} units are "
                f"allocated to orders; reserved cannot drop to {reserved}"
            )
        existing = imp.conn.execute(
            "SELECT id, qty_units FROM stock WHERE lot_id = ? AND location_id = ?",
            (lot_id, location_id),
        ).fetchone()
        key = f"{customer_code}/{sku}/{lot_code}@{location_code}"
        if existing is None:
            imp.conn.execute(
                "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, "
                "updated_at) VALUES (?, ?, ?, ?, ?)",
                (lot_id, location_id, qty, reserved, _timestamp(row, "updated_at")),
            )
            imp._movement(kind="opening", lot_id=lot_id, location_id=location_id, qty=qty)
            imp.counts["stock"]["created"] += 1
        elif imp.conflict("stock", key) == "update":
            delta = qty - int(existing["qty_units"])
            imp.conn.execute(
                "UPDATE stock SET qty_units = ?, reserved_units = ?, updated_at = ? WHERE id = ?",
                (qty, reserved, _timestamp(row, "updated_at"), int(existing["id"])),
            )
            imp._movement(kind="adjust", lot_id=lot_id, location_id=location_id, qty=delta)
            imp.counts["stock"]["updated"] += 1

    imp._each("stock", rows, handle)
