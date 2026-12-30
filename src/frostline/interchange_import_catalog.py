"""Catalog master-data handlers for snapshot import.

Customers, locations, and products, split out of
:mod:`frostline.interchange_import_master`, which re-exports them so
the importer keeps one import site. Guards mirror the services: a
closed customer is terminal, stored stock pins a location's chamber,
kind, capacity, and status, and a product's temperature class cannot
change under stored stock.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.catalog_temperature import validate_allowed_chamber_kinds
from frostline.errors import StateError, ValidationError
from frostline.interchange_import_common import (
    _int,
    _opt_int,
    _resolve_code,
    _text,
    _timestamp,
)
from frostline.validation import (
    optional_email,
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _required_terms(row: dict[str, Any], existing: int | None) -> int:
    """Billing terms from the row; never an assumed number of days.

    A row updating a stored customer may omit terms and keep the
    agreed value already stored; a new customer must state them.
    """
    terms = _opt_int(row, "billing_terms_days")
    if terms is None:
        if existing is not None:
            return existing
        raise ValidationError(
            "billing_terms_days is required for a new customer: state "
            "the payment terms from the customer agreement; Frostline "
            "does not assume terms"
        )
    return require_non_negative_int(terms, field="billing_terms_days")


def _required_temp_class(row: dict[str, Any], existing: str | None) -> str:
    """Temperature class from the row; never an assumed class.

    A row updating a stored product may omit the class and keep the
    stored one; a new product must state it.
    """
    temp_class = _text(row, "temp_class")
    if not temp_class:
        if existing is not None:
            return existing
        raise ValidationError(
            "temp_class is required for a new product: choose frozen, "
            "chilled, or ambient from the product specification; "
            "Frostline does not assume a class"
        )
    return require_choice(temp_class, ("frozen", "chilled", "ambient"), field="temp_class")


def import_customers(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="customer code")
        existing_row = imp.conn.execute(
            "SELECT * FROM customers WHERE code = ?", (code,)
        ).fetchone()
        values = (
            require_text(_text(row, "name"), field="name"),
            optional_email(_text(row, "email") or None),
            optional_text(_text(row, "phone"), field="phone", max_length=40),
            _required_terms(
                row,
                int(existing_row["billing_terms_days"]) if existing_row is not None else None,
            ),
            require_non_negative_int(_int(row, "credit_limit_cents"), field="credit_limit_cents"),
            require_choice(
                _text(row, "status", default="active"),
                ("active", "suspended", "closed"),
                field="status",
            ),
        )
        existing = int(existing_row["id"]) if existing_row is not None else None
        if existing is None:
            imp.conn.execute(
                "INSERT INTO customers (code, name, email, phone, billing_terms_days, "
                "credit_limit_cents, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (code, *values, _timestamp(row, "created_at")),
            )
            imp.counts["customers"]["created"] += 1
            imp.created_keys.add(("customers", code))
        elif imp.conflict("customers", code) == "update":
            # A closed account is terminal: an identical re-import
            # converges, but import must not resurrect or rewrite
            # it (the same guard CSV import applies).
            if existing_row is not None and str(existing_row["status"]) == "closed":
                current = (
                    str(existing_row["name"]),
                    str(existing_row["email"]),
                    str(existing_row["phone"]),
                    int(existing_row["billing_terms_days"]),
                    int(existing_row["credit_limit_cents"]),
                    str(existing_row["status"]),
                )
                if tuple(values) != current:
                    raise StateError(f"customer {code} is closed; snapshot import cannot modify it")
            imp.conn.execute(
                "UPDATE customers SET name = ?, email = ?, phone = ?, "
                "billing_terms_days = ?, credit_limit_cents = ?, status = ? WHERE id = ?",
                (*values, existing),
            )
            imp.counts["customers"]["updated"] += 1

    imp._each("customers", rows, handle)


def _required_kind(row: dict[str, Any], existing: str | None) -> str:
    """Location kind from the row; never an assumed kind.

    A missing kind is the same silence as a blank one: a row
    updating a stored location may omit it and keep the kind
    already stated, but a new location must state its kind --
    guessing ``pallet`` would invent a slot nobody described and
    can change what the location means (a shelf read as pallet).
    """
    kind = _text(row, "kind")
    if not kind:
        if existing is not None:
            return existing
        raise ValidationError(
            "kind is required for a new location; blank or missing "
            "cells are not guessed, so give one of: pallet, shelf, "
            "bulk, quarantine, dock"
        )
    return require_choice(
        kind,
        ("pallet", "shelf", "bulk", "quarantine", "dock"),
        field="kind",
    )


def import_locations(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="location code")
        chamber_code = require_code(_text(row, "chamber_code"), field="chamber_code")
        chamber_id = _resolve_code(imp.conn, "chambers", "chamber", chamber_code)
        existing_row = imp.conn.execute(
            "SELECT * FROM locations WHERE code = ?", (code,)
        ).fetchone()
        values = (
            chamber_id,
            optional_text(_text(row, "aisle"), field="aisle", max_length=30),
            optional_text(_text(row, "rack"), field="rack", max_length=30),
            optional_text(_text(row, "level"), field="level", max_length=30),
            optional_text(_text(row, "position"), field="position", max_length=30),
            _required_kind(
                row,
                str(existing_row["kind"]) if existing_row is not None else None,
            ),
            require_non_negative_int(_int(row, "capacity_units"), field="capacity_units"),
            require_choice(
                _text(row, "status", default="active"),
                ("active", "blocked", "decommissioned"),
                field="status",
            ),
        )
        existing = int(existing_row["id"]) if existing_row is not None else None
        if existing is None:
            imp.conn.execute(
                "INSERT INTO locations (code, chamber_id, aisle, rack, level, position, "
                "kind, capacity_units, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (code, *values, _timestamp(row, "created_at")),
            )
            imp.counts["locations"]["created"] += 1
        elif imp.conflict("locations", code) == "update":
            # Stored stock pins a location's identity: import must
            # not move it between chambers, re-kind it (which
            # would hide or expose quarantined units), shrink its
            # capacity below what it holds, or block it under stock.
            stored = int(
                imp.conn.execute(
                    "SELECT COALESCE(SUM(qty_units), 0) FROM stock WHERE location_id = ?",
                    (existing,),
                ).fetchone()[0]
            )
            if stored > 0 and existing_row is not None:
                if int(existing_row["chamber_id"]) != chamber_id:
                    raise StateError(
                        f"location {code} holds {stored} units; it cannot move to another chamber"
                    )
                if str(existing_row["kind"]) != str(values[5]):
                    raise StateError(
                        f"location {code} holds {stored} units; its kind cannot change under stock"
                    )
                if 0 < int(values[6]) < stored:
                    raise StateError(
                        f"location {code} holds {stored} units; "
                        f"capacity cannot shrink to {values[6]}"
                    )
                if str(values[7]) in ("blocked", "decommissioned"):
                    raise StateError(
                        f"location {code} holds {stored} units; "
                        f"it cannot become {values[7]} under stock"
                    )
            imp.conn.execute(
                "UPDATE locations SET chamber_id = ?, aisle = ?, rack = ?, level = ?, "
                "position = ?, kind = ?, capacity_units = ?, status = ? WHERE id = ?",
                (*values, existing),
            )
            imp.counts["locations"]["updated"] += 1

    imp._each("locations", rows, handle)


def import_products(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        customer_id = _resolve_code(imp.conn, "customers", "customer", customer_code)
        sku = require_code(_text(row, "sku"), field="sku")
        existing_row = imp.conn.execute(
            "SELECT * FROM products WHERE customer_id = ? AND sku = ?",
            (customer_id, sku),
        ).fetchone()
        # Allowed chamber kinds are the operator's stated choice: a
        # row may carry them, or omit them and keep the stored kinds
        # (none for a new product, refused at putaway until stated).
        raw_kinds = row.get("allowed_chamber_kinds")
        if raw_kinds is None or raw_kinds == "":
            allowed_kinds = (
                existing_row["allowed_chamber_kinds"] if existing_row is not None else None
            )
        elif isinstance(raw_kinds, (str, list)):
            allowed_kinds = ",".join(validate_allowed_chamber_kinds(raw_kinds))
        else:
            raise ValidationError(
                f"allowed_chamber_kinds must be a string or list, got {raw_kinds!r}"
            )
        values = (
            require_text(_text(row, "name"), field="name"),
            require_text(_text(row, "unit", default="case"), field="unit", max_length=30),
            _required_temp_class(
                row,
                str(existing_row["temp_class"]) if existing_row is not None else None,
            ),
            allowed_kinds,
            require_non_negative_int(_int(row, "shelf_life_days"), field="shelf_life_days"),
            require_non_negative_int(_int(row, "weight_grams"), field="weight_grams"),
            require_choice(
                _text(row, "status", default="active"),
                ("active", "discontinued"),
                field="status",
            ),
        )
        existing = int(existing_row["id"]) if existing_row is not None else None
        if existing is None:
            imp.conn.execute(
                "INSERT INTO products (customer_id, sku, name, unit, temp_class, "
                "allowed_chamber_kinds, shelf_life_days, weight_grams, status, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (customer_id, sku, *values, _timestamp(row, "created_at")),
            )
            imp.counts["products"]["created"] += 1
        elif imp.conflict("products", f"{customer_code}/{sku}") == "update":
            # Reclassifying temperature under stored stock would
            # strand frozen goods in a chamber that no longer
            # counts as cold enough for them.
            if existing_row is not None and str(existing_row["temp_class"]) != str(values[2]):
                stored = int(
                    imp.conn.execute(
                        "SELECT COALESCE(SUM(stock.qty_units), 0) FROM stock "
                        "JOIN lots ON lots.id = stock.lot_id WHERE lots.product_id = ?",
                        (existing,),
                    ).fetchone()[0]
                )
                if stored > 0:
                    raise StateError(
                        f"product {customer_code}/{sku} has {stored} units stored; "
                        "its temperature class cannot change"
                    )
            imp.conn.execute(
                "UPDATE products SET name = ?, unit = ?, temp_class = ?, "
                "allowed_chamber_kinds = ?, shelf_life_days = ?, "
                "weight_grams = ?, status = ? WHERE id = ?",
                (*values, existing),
            )
            imp.counts["products"]["updated"] += 1

    imp._each("products", rows, handle)
