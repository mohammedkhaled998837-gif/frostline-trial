"""Catalog resolution checks for staged EDI 940 orders (split).

Split out of ``edi`` for size; re-exported there so callers see one
EDI module. Each helper checks one facet of a parsed order spec
against the live catalog and returns per-segment errors to stage
alongside the order instead of raising.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.edi_parse import _error, _Segment
from frostline.errors import ValidationError
from frostline.validation import require_code


def _reference_errors(
    conn: sqlite3.Connection, spec: dict[str, Any], seen_refs: set[str]
) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    segment: _Segment = spec["_reference_segment"]
    try:
        reference = require_code(spec["reference"], field="order reference")
        spec["reference"] = reference
    except ValidationError as exc:
        errors.append(_error(segment, str(exc)))
        reference = ""
    if reference:
        if reference in seen_refs:
            errors.append(_error(segment, f"order reference {reference} repeats in this file"))
        seen_refs.add(reference)
        existing = conn.execute(
            "SELECT id FROM orders WHERE UPPER(reference) = ?", (reference,)
        ).fetchone()
        if existing is not None:
            errors.append(_error(segment, f"order reference {reference} already exists"))
    if len(spec["carrier"]) > 100:
        errors.append(_error(segment, "carrier must be at most 100 characters"))
    if len(spec["note"]) > 500:
        errors.append(_error(segment, "order note must be at most 500 characters"))
    return errors


def _customer_id(
    conn: sqlite3.Connection, spec: dict[str, Any], errors: list[dict[str, Any]]
) -> int | None:
    segment: _Segment = spec["_customer_segment"]
    try:
        customer_code = require_code(spec["customer_code"], field="customer code")
        spec["customer_code"] = customer_code
    except ValidationError as exc:
        errors.append(_error(segment, str(exc)))
        return None
    customer = conn.execute(
        "SELECT id, status FROM customers WHERE UPPER(code) = ?", (customer_code,)
    ).fetchone()
    if customer is None:
        errors.append(_error(segment, f"customer not found: {customer_code!r}"))
        return None
    if str(customer["status"]) == "closed":
        errors.append(_error(segment, f"customer {customer_code} is closed; no new orders"))
        return None
    return int(customer["id"])


def _line_errors(
    conn: sqlite3.Connection, spec: dict[str, Any], customer_id: int
) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for line in spec["lines"]:
        segment: _Segment = (line["segment_index"], "W01", [], "")
        try:
            sku = require_code(line["sku"], field="sku")
            line["sku"] = sku
        except ValidationError as exc:
            errors.append(_error(segment, str(exc)))
            continue
        product = conn.execute(
            "SELECT status FROM products WHERE customer_id = ? AND UPPER(sku) = ?",
            (customer_id, sku),
        ).fetchone()
        if product is None:
            errors.append(_error(segment, f"product not found: {sku!r}"))
        elif str(product["status"]) != "active":
            errors.append(_error(segment, f"product {sku} is {product['status']}"))
    return errors


def _resolution_errors(
    conn: sqlite3.Connection, spec: dict[str, Any], seen_refs: set[str]
) -> list[dict[str, Any]]:
    """Check a spec against the catalog; unknown refs are staged errors."""
    errors = _reference_errors(conn, spec, seen_refs)
    customer_id = _customer_id(conn, spec, errors)
    if customer_id is not None:
        errors.extend(_line_errors(conn, spec, customer_id))
    return errors
