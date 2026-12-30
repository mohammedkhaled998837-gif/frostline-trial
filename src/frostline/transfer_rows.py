"""Per-entity CSV row importers for :mod:`frostline.transfer`.

Each handler takes one parsed row (header name to raw text) and
returns ``created``, ``updated``, or ``skipped``. Handlers enforce the
same guards as the corresponding services: import is a bulk door into
the same warehouse, not a way around its rules. The engine in
``transfer`` owns header validation, savepoints, and reporting.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from frostline.catalog_temperature import validate_allowed_chamber_kinds
from frostline.chambers_excursion_engine import (
    _deviation,
    _Reading,
    reconcile_out_of_band,
    reconcile_return_to_range,
)
from frostline.errors import CapacityError, NotFoundError, StateError, ValidationError
from frostline.inventory_common import ensure_temperature_compatible, record_movement
from frostline.timeutil import now_ts, parse_date, require_not_future, today_utc
from frostline.validation import (
    optional_email,
    optional_text,
    parse_temp_milli,
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
    require_temp_milli,
    require_text,
)


def _field(row: dict[str, str], name: str) -> str:
    return (row.get(name) or "").strip()


def _int_field(row: dict[str, str], name: str, *, default: int) -> int:
    raw = _field(row, name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"{name} must be a whole number, got {raw!r}") from None


def _lookup_id(
    conn: sqlite3.Connection, sql: str, params: tuple[object, ...], entity: str, ident: object
) -> int:
    row = conn.execute(sql, params).fetchone()
    if row is None:
        raise NotFoundError(entity, ident)
    return int(row[0])


def _import_customer(conn: sqlite3.Connection, row: dict[str, str]) -> str:
    code = require_code(_field(row, "code"), field="code")
    name = require_text(_field(row, "name"), field="name")
    email = optional_email(_field(row, "email") or None)
    phone = optional_text(_field(row, "phone"), field="phone", max_length=40)
    existing = conn.execute("SELECT * FROM customers WHERE code = ?", (code,)).fetchone()
    if _field(row, "billing_terms_days"):
        terms = require_non_negative_int(
            _int_field(row, "billing_terms_days", default=0), field="billing_terms_days"
        )
    elif existing is not None:
        # An update file that omits terms keeps the agreed terms
        # already stored; it never resets them to an assumed value.
        terms = int(existing["billing_terms_days"])
    else:
        raise ValidationError(
            "billing_terms_days is required for a new customer: state "
            "the payment terms from the customer agreement; Frostline "
            "does not assume terms"
        )
    credit = require_non_negative_int(
        _int_field(row, "credit_limit_cents", default=0), field="credit_limit_cents"
    )
    status = require_choice(
        _field(row, "status") or "active", ("active", "suspended", "closed"), field="status"
    )
    if existing is None:
        conn.execute(
            "INSERT INTO customers (code, name, email, phone, billing_terms_days, "
            "credit_limit_cents, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (code, name, email, phone, terms, credit, status, now_ts()),
        )
        return "created"
    if str(existing["status"]) == "closed":
        # Closed is terminal in the catalog service; import must not
        # resurrect or rewrite a closed account. An identical
        # re-import (export round-trip) converges as a skip.
        identical = (
            str(existing["name"]) == name
            and str(existing["email"]) == email
            and str(existing["phone"]) == phone
            and int(existing["billing_terms_days"]) == terms
            and int(existing["credit_limit_cents"]) == credit
            and status == "closed"
        )
        if identical:
            return "skipped"
        raise StateError(f"customer {code} is closed; import cannot modify it")
    conn.execute(
        "UPDATE customers SET name = ?, email = ?, phone = ?, billing_terms_days = ?, "
        "credit_limit_cents = ?, status = ? WHERE id = ?",
        (name, email, phone, terms, credit, status, int(existing["id"])),
    )
    return "updated"


def _import_product(conn: sqlite3.Connection, row: dict[str, str]) -> str:
    customer_code = require_code(_field(row, "customer_code"), field="customer_code")
    customer_id = _lookup_id(
        conn,
        "SELECT id FROM customers WHERE code = ?",
        (customer_code,),
        "customer",
        customer_code,
    )
    sku = require_code(_field(row, "sku"), field="sku")
    name = require_text(_field(row, "name"), field="name")
    unit = require_text(_field(row, "unit") or "case", field="unit", max_length=30)
    existing = conn.execute(
        "SELECT id, temp_class, allowed_chamber_kinds FROM products "
        "WHERE customer_id = ? AND sku = ?",
        (customer_id, sku),
    ).fetchone()
    if _field(row, "allowed_chamber_kinds"):
        allowed_kinds: str | None = ",".join(
            validate_allowed_chamber_kinds(_field(row, "allowed_chamber_kinds"))
        )
    elif existing is not None:
        # Omitting the kinds keeps the operator's stored choice.
        allowed_kinds = existing["allowed_chamber_kinds"]
    else:
        allowed_kinds = None
    if _field(row, "temp_class"):
        temp_class = require_choice(
            _field(row, "temp_class"),
            ("frozen", "chilled", "ambient"),
            field="temp_class",
        )
    elif existing is not None:
        # An update file that omits the class keeps the class already
        # stored; it never reclassifies goods by assumption.
        temp_class = str(existing["temp_class"])
    else:
        raise ValidationError(
            "temp_class is required for a new product: choose frozen, "
            "chilled, or ambient from the product specification; "
            "Frostline does not assume a class"
        )
    shelf = require_non_negative_int(
        _int_field(row, "shelf_life_days", default=0), field="shelf_life_days"
    )
    weight = require_non_negative_int(
        _int_field(row, "weight_grams", default=0), field="weight_grams"
    )
    status = require_choice(
        _field(row, "status") or "active", ("active", "discontinued"), field="status"
    )
    if existing is not None and str(existing["temp_class"]) != temp_class:
        # Mirrors the catalog guard: reclassifying temperature with
        # stock on hand would strand goods in the wrong chamber kind.
        on_hand = conn.execute(
            "SELECT COALESCE(SUM(s.qty_units), 0) FROM stock s "
            "JOIN lots l ON l.id = s.lot_id WHERE l.product_id = ?",
            (int(existing["id"]),),
        ).fetchone()[0]
        if int(on_hand) > 0:
            raise StateError(
                f"product {customer_code}/{sku} holds {on_hand} units; "
                "its temperature class cannot change via import"
            )
    if existing is None:
        conn.execute(
            "INSERT INTO products (customer_id, sku, name, unit, temp_class, "
            "allowed_chamber_kinds, shelf_life_days, weight_grams, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                customer_id,
                sku,
                name,
                unit,
                temp_class,
                allowed_kinds,
                shelf,
                weight,
                status,
                now_ts(),
            ),
        )
        return "created"
    conn.execute(
        "UPDATE products SET name = ?, unit = ?, temp_class = ?, "
        "allowed_chamber_kinds = ?, shelf_life_days = ?, "
        "weight_grams = ?, status = ? WHERE id = ?",
        (name, unit, temp_class, allowed_kinds, shelf, weight, status, int(existing["id"])),
    )
    return "updated"


def _import_location(conn: sqlite3.Connection, row: dict[str, str]) -> str:
    code = require_code(_field(row, "code"), field="code")
    chamber_code = require_code(_field(row, "chamber_code"), field="chamber_code")
    chamber_id = _lookup_id(
        conn,
        "SELECT id FROM chambers WHERE code = ?",
        (chamber_code,),
        "chamber",
        chamber_code,
    )
    existing = conn.execute("SELECT * FROM locations WHERE code = ?", (code,)).fetchone()
    raw_kind = _field(row, "kind")
    if raw_kind:
        kind = require_choice(
            raw_kind,
            ("pallet", "shelf", "bulk", "quarantine", "dock"),
            field="kind",
        )
    elif existing is not None:
        # A blank kind on an update keeps the kind already stated
        # for the location; it is never guessed for a new one.
        kind = str(existing["kind"])
    else:
        raise ValidationError(
            "kind is required for a new location; blank cells are not "
            "guessed, so give one of: pallet, shelf, bulk, quarantine, dock"
        )
    capacity = require_non_negative_int(
        _int_field(row, "capacity_units", default=0), field="capacity_units"
    )
    status = require_choice(
        _field(row, "status") or "active",
        ("active", "blocked", "decommissioned"),
        field="status",
    )
    parts = tuple(
        optional_text(_field(row, name), field=name, max_length=30)
        for name in ("aisle", "rack", "level", "position")
    )
    if existing is None:
        conn.execute(
            "INSERT INTO locations (chamber_id, code, aisle, rack, level, position, "
            "kind, capacity_units, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (chamber_id, code, *parts, kind, capacity, status, now_ts()),
        )
        return "created"
    # Chamber and kind are identity in the locations service, and its
    # capacity/status guards protect stored stock; import upserts
    # must not walk around any of them.
    if int(existing["chamber_id"]) != chamber_id:
        raise StateError(
            f"location {code} already exists in another chamber; "
            "import cannot move it between chambers"
        )
    stored = int(
        conn.execute(
            "SELECT COALESCE(SUM(qty_units), 0) FROM stock WHERE location_id = ?",
            (int(existing["id"]),),
        ).fetchone()[0]
    )
    if kind != str(existing["kind"]) and stored > 0:
        raise StateError(f"location {code} holds {stored} units; its kind cannot change via import")
    if 0 < capacity < stored:
        raise StateError(
            f"location {code} holds {stored} units; capacity cannot shrink to {capacity}"
        )
    if status in ("blocked", "decommissioned") and stored > 0:
        raise StateError(
            f"location {code} holds {stored} units; move the stock out before marking it {status}"
        )
    conn.execute(
        "UPDATE locations SET chamber_id = ?, aisle = ?, rack = ?, level = ?, "
        "position = ?, kind = ?, capacity_units = ?, status = ? WHERE id = ?",
        (chamber_id, *parts, kind, capacity, status, int(existing["id"])),
    )
    return "updated"


def _import_reading(conn: sqlite3.Connection, row: dict[str, str]) -> str:
    sensor_code = require_code(_field(row, "sensor_code"), field="sensor_code")
    sensor_id = _lookup_id(
        conn, "SELECT id FROM sensors WHERE code = ?", (sensor_code,), "sensor", sensor_code
    )
    recorded_at = require_not_future(_field(row, "recorded_at"), field="recorded_at")
    temp_c, temp_milli = _field(row, "temp_c"), _field(row, "temp_milli")
    if bool(temp_c) == bool(temp_milli):
        raise ValidationError("give exactly one of temp_c or temp_milli per reading")
    milli = (
        parse_temp_milli(temp_c, field="temp_c")
        if temp_c
        else require_temp_milli(_int_field(row, "temp_milli", default=0), field="temp_milli")
    )
    same_moment = conn.execute(
        "SELECT temp_milli FROM readings WHERE sensor_id = ? AND recorded_at = ?",
        (sensor_id, recorded_at),
    ).fetchone()
    if same_moment is not None:
        if int(same_moment["temp_milli"]) == milli:
            return "skipped"
        raise ValidationError(
            f"sensor {sensor_code} already has a reading at {recorded_at} "
            "with a different temperature; refusing a conflicting import row"
        )
    conn.execute(
        "INSERT INTO readings (sensor_id, recorded_at, temp_milli, source) "
        "VALUES (?, ?, ?, 'import')",
        (sensor_id, recorded_at, milli),
    )
    sensor = conn.execute("SELECT * FROM sensors WHERE id = ?", (sensor_id,)).fetchone()
    chamber = conn.execute(
        "SELECT * FROM chambers WHERE id = ?", (sensor["chamber_id"],)
    ).fetchone()
    direction, deviation = _deviation(
        milli, int(chamber["temp_min_milli"]), int(chamber["temp_max_milli"])
    )
    if direction:
        # A logger file arriving late is still evidence of an
        # incident: the breach raises an excursion to acknowledge
        # and resolve with a note, exactly like a live reading.
        reconcile_out_of_band(
            conn,
            _Reading(
                chamber=chamber,
                sensor=sensor,
                direction=direction,
                deviation=deviation,
                temp_milli=milli,
                recorded_at=recorded_at,
                actor=None,
            ),
        )
    else:
        reconcile_return_to_range(
            conn, chamber=chamber, sensor=sensor, recorded_at=recorded_at, actor=None
        )
    return "created"


def _check_stock_placement(
    conn: sqlite3.Connection,
    product: sqlite3.Row,
    location: sqlite3.Row,
    location_code: str,
) -> None:
    """Opening stock obeys the same placement rules as a putaway."""
    if str(location["status"]) != "active":
        raise ValidationError(
            f"location {location_code} is {location['status']}; opening stock needs active"
        )
    if str(location["chamber_status"]) != "active":
        raise StateError(
            f"chamber {location['chamber_code']} is {location['chamber_status']}; "
            "opening stock needs an active chamber"
        )
    ensure_temperature_compatible(conn, product, location)


def _import_stock(
    conn: sqlite3.Connection,
    row: dict[str, str],
    actor: str | None,
    *,
    entry_kind: str,
    reference: str,
    charge_receiving: bool,
) -> str:
    customer_code = require_code(_field(row, "customer_code"), field="customer_code")
    sku = require_code(_field(row, "sku"), field="sku")
    product = conn.execute(
        "SELECT p.id, p.id AS product_id, p.temp_class, c.status AS customer_status "
        "FROM products p JOIN customers c ON c.id = p.customer_id "
        "WHERE c.code = ? AND p.sku = ?",
        (customer_code, sku),
    ).fetchone()
    if product is None:
        raise NotFoundError("product", f"{customer_code}/{sku}")
    if str(product["customer_status"]) == "closed":
        raise StateError(f"customer {customer_code} is closed; opening stock cannot be added")
    lot_code = require_code(_field(row, "lot_code"), field="lot_code")
    expiry = _field(row, "expiry_date")
    if expiry:
        expiry = parse_date(expiry, field="expiry_date").isoformat()
        if expiry < today_utc().isoformat():
            raise ValidationError(
                f"lot {lot_code} expired on {expiry}; expired opening stock "
                "cannot be imported as available"
            )
    location_code = require_code(_field(row, "location_code"), field="location_code")
    location = conn.execute(
        "SELECT l.id, l.code, l.kind, l.capacity_units, l.status, "
        "ch.code AS chamber_code, ch.kind AS chamber_kind, ch.status AS chamber_status "
        "FROM locations l JOIN chambers ch ON ch.id = l.chamber_id WHERE l.code = ?",
        (location_code,),
    ).fetchone()
    if location is None:
        raise NotFoundError("location", location_code)
    _check_stock_placement(conn, product, location, location_code)
    qty = require_positive_int(_int_field(row, "qty_units", default=0), field="qty_units")
    capacity = int(location["capacity_units"])
    if capacity > 0:
        held = conn.execute(
            "SELECT COALESCE(SUM(qty_units), 0) AS n FROM stock WHERE location_id = ?",
            (int(location["id"]),),
        ).fetchone()
        if int(held["n"]) + qty > capacity:
            raise CapacityError(
                f"location {location_code} holds {held['n']} of {capacity} units; "
                f"adding {qty} exceeds capacity"
            )
    lot = conn.execute(
        "SELECT id, expiry_date, status FROM lots WHERE product_id = ? AND lot_code = ?",
        (int(product["id"]), lot_code),
    ).fetchone()
    if lot is None:
        cursor = conn.execute(
            "INSERT INTO lots (product_id, lot_code, expiry_date, received_at, status, "
            "created_at) VALUES (?, ?, ?, ?, 'available', ?)",
            (int(product["id"]), lot_code, expiry, now_ts(), now_ts()),
        )
        lot_id = int(cursor.lastrowid or 0)
    else:
        lot_id = int(lot["id"])
        if expiry and str(lot["expiry_date"]) and expiry != str(lot["expiry_date"]):
            raise ValidationError(
                f"lot {lot_code} already expires {lot['expiry_date']}, not {expiry}"
            )
        if str(lot["status"]) in ("damaged", "expired", "depleted"):
            raise ValidationError(f"lot {lot_code} is {lot['status']}; cannot add stock")
        if expiry and not str(lot["expiry_date"]):
            conn.execute("UPDATE lots SET expiry_date = ? WHERE id = ?", (expiry, lot_id))
    conn.execute(
        "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, updated_at) "
        "VALUES (?, ?, ?, 0, ?) ON CONFLICT(lot_id, location_id) "
        "DO UPDATE SET qty_units = qty_units + excluded.qty_units, "
        "updated_at = excluded.updated_at",
        (lot_id, int(location["id"]), qty, now_ts()),
    )
    record_movement(
        conn,
        kind="receive" if entry_kind == "receiving" else "opening",
        lot_id=lot_id,
        qty_units=qty,
        from_location_id=None,
        to_location_id=int(location["id"]),
        reference=reference,
        actor=actor,
        note=(
            f"receiving import under authorization {reference}"
            if entry_kind == "receiving"
            else "opening balance import"
        ),
        charge_receiving=charge_receiving,
    )
    return "created"


_ROW_IMPORTERS: dict[str, Callable[[sqlite3.Connection, dict[str, str]], str]] = {
    "customers": _import_customer,
    "products": _import_product,
    "locations": _import_location,
    "readings": _import_reading,
}
