"""Bulk order import from CSV or JSON feeds.

Customers and marketplaces send orders in batches; typing them one by
one invites errors. This importer accepts either shape:

- **CSV** with one row per order line. Rows sharing a ``reference``
  form one order. Columns: ``reference``, ``customer_code``, ``sku``,
  ``qty`` (required) and ``requested_ship_at``, ``carrier``,
  ``priority``, ``note`` (optional, taken from the first row of each
  order; later rows for the same reference must not contradict the
  customer).
- **JSON** as ``{"orders": [...]}`` or a bare list, each order an
  object with ``reference``, ``customer_code``, optional
  ``requested_ship_at``/``carrier``/``priority``/``note``, and
  ``lines``: a list of ``{"sku": ..., "qty": ...}``.

Guarantees:

- **Per-order atomicity.** Each order is created whole or not at all
  (the orders service validates every line before inserting), and one
  bad order never blocks the rest of the batch. Every failure is
  reported with its reference and reason.
- **Duplicates are explicit.** A reference that already exists is an
  error by default, so re-running a file cannot silently double-book;
  ``on_duplicate="skip"`` reports it as skipped instead, which makes
  re-running a partially applied feed safe and idempotent.
- **Dry run validates** customer, products, quantities, dates, and
  reference availability without creating anything.
- Imported orders are drafts. Confirmation (FEFO allocation and the
  credit guard) stays an operator decision, exactly as if the order
  had been typed in.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path
from typing import Any

from frostline import audit, db, orders
from frostline.errors import ConflictError, FrostlineError, NotFoundError, ValidationError
from frostline.import_text import (
    check_delimiter_match,
    check_no_double_encoded_text,
    check_no_replacement_characters,
    csv_delimiter,
    read_import_file,
)
from frostline.timeutil import normalize_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_positive_int,
)

_CSV_REQUIRED = ("reference", "customer_code", "sku", "qty")
_CSV_OPTIONAL = ("requested_ship_at", "carrier", "priority", "note")
DUPLICATE_POLICIES = ("error", "skip")


def _order_spec(raw: Any, *, index: int) -> dict[str, Any]:
    """Normalize one JSON order object into an import spec."""
    if not isinstance(raw, dict):
        raise ValidationError(f"order #{index} must be an object")
    unknown = sorted(
        set(raw)
        - {
            "reference",
            "customer_code",
            "requested_ship_at",
            "carrier",
            "priority",
            "note",
            "lines",
        }
    )
    if unknown:
        raise ValidationError(f"order #{index}: unknown fields: {', '.join(unknown)}")
    lines_raw = raw.get("lines")
    if not isinstance(lines_raw, list) or not lines_raw:
        raise ValidationError(f"order #{index}: lines must be a non-empty list")
    lines: list[tuple[str, int]] = []
    for line in lines_raw:
        if not isinstance(line, dict) or set(line) - {"sku", "qty"}:
            raise ValidationError(f"order #{index}: each line needs sku and qty only")
        sku = line.get("sku")
        qty = line.get("qty")
        if not isinstance(sku, str):
            raise ValidationError(f"order #{index}: line sku must be text")
        if isinstance(qty, bool) or not isinstance(qty, int):
            raise ValidationError(f"order #{index}: line qty must be a whole number")
        lines.append((sku, qty))
    priority = raw.get("priority", 0)
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise ValidationError(f"order #{index}: priority must be a whole number")
    for field in ("reference", "customer_code", "requested_ship_at", "carrier", "note"):
        if field in raw and raw[field] is not None and not isinstance(raw[field], str):
            raise ValidationError(f"order #{index}: {field} must be text")
    return {
        "reference": raw.get("reference") or "",
        "customer_code": raw.get("customer_code") or "",
        "requested_ship_at": raw.get("requested_ship_at") or None,
        "carrier": raw.get("carrier") or None,
        "priority": priority,
        "note": raw.get("note") or None,
        "lines": lines,
    }


def _specs_from_json(text: str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"order feed is not valid JSON: {exc}") from exc
    if isinstance(document, dict):
        raw_orders = document.get("orders")
        if not isinstance(raw_orders, list):
            raise ValidationError('JSON order feed must be a list or {"orders": [...]}')
    elif isinstance(document, list):
        raw_orders = document
    else:
        raise ValidationError('JSON order feed must be a list or {"orders": [...]}')
    specs: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for index, raw in enumerate(raw_orders):
        spec, error = _spec_or_error(raw, index=index)
        if spec is not None:
            specs.append(spec)
        if error is not None:
            errors.append(error)
    return specs, errors


def _spec_or_error(raw: Any, *, index: int) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    try:
        return _order_spec(raw, index=index), None
    except ValidationError as exc:
        reference = ""
        if isinstance(raw, dict) and isinstance(raw.get("reference"), str):
            reference = raw["reference"]
        return None, {"reference": reference or f"#{index}", "error": str(exc)}


def _csv_row_values(row: dict[str, str], line_number: int) -> tuple[int, int, list[str]]:
    """Quantity and priority for one CSV row, with every problem found.

    A blank quantity must not hide a ship date typed the wrong way
    behind it, or the operator fixes one mistake and only then meets
    the next on the following check.
    """
    errors: list[str] = []
    qty = 0
    try:
        qty = int(row.get("qty", ""))
    except ValueError:
        errors.append(f"row {line_number}: qty must be a whole number")
    priority = 0
    if row.get("priority"):
        try:
            priority = int(row["priority"])
        except ValueError:
            errors.append(f"row {line_number}: priority must be a whole number")
    if row.get("requested_ship_at"):
        try:
            normalize_ts(row["requested_ship_at"], field="requested ship time")
        except FrostlineError as exc:
            errors.append(f"row {line_number}: {exc}")
    return qty, priority, errors


def _specs_from_csv(text: str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    check_delimiter_match(text)
    check_no_replacement_characters(text)
    check_no_double_encoded_text(text)
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter=csv_delimiter(text))
    if not reader.fieldnames:
        raise ValidationError(
            f"order CSV is empty; expected columns: {', '.join(_CSV_REQUIRED + _CSV_OPTIONAL)}"
        )
    header = [name.strip().lower() for name in reader.fieldnames if name and name.strip()]
    unknown = [name for name in header if name not in _CSV_REQUIRED + _CSV_OPTIONAL]
    missing = [name for name in _CSV_REQUIRED if name not in header]
    if unknown or missing:
        problems = []
        if missing:
            problems.append(f"missing required columns: {', '.join(missing)}")
        if unknown:
            problems.append(f"unknown columns: {', '.join(unknown)}")
        raise ValidationError(
            f"invalid order CSV header ({'; '.join(problems)}); "
            f"expected columns: {', '.join(_CSV_REQUIRED + _CSV_OPTIONAL)}"
        )
    grouped: dict[str, dict[str, Any]] = {}
    order_of_refs: list[str] = []
    errors: list[dict[str, str]] = []
    seen_rows: dict[tuple[str, ...], int] = {}
    for line_number, raw in enumerate(reader, start=2):
        row = {
            key.strip().lower(): (value or "").strip()
            for key, value in raw.items()
            if key and key.strip()
        }
        if not any(row.values()):
            continue
        reference = row.get("reference", "")
        row_key = tuple(row.get(name, "") for name in header)
        if row_key in seen_rows:
            errors.append(
                {
                    "reference": reference or f"row {line_number}",
                    "error": f"row {line_number}: duplicate of row "
                    f"{seen_rows[row_key]}; the same order line appears "
                    "twice and would double the quantity",
                }
            )
            if reference in grouped:
                grouped[reference]["lines"] = []
                grouped[reference]["invalid"] = True
            continue
        seen_rows[row_key] = line_number
        qty, priority, row_errors = _csv_row_values(row, line_number)
        if row_errors:
            errors.extend(
                {"reference": reference or f"row {line_number}", "error": message}
                for message in row_errors
            )
            continue
        if reference not in grouped:
            grouped[reference] = {
                "reference": reference,
                "customer_code": row.get("customer_code", ""),
                "requested_ship_at": row.get("requested_ship_at") or None,
                "carrier": row.get("carrier") or None,
                "priority": priority,
                "note": row.get("note") or None,
                "lines": [],
            }
            order_of_refs.append(reference)
        spec = grouped[reference]
        if row.get("customer_code", "") != spec["customer_code"]:
            errors.append(
                {
                    "reference": reference,
                    "error": f"row {line_number}: customer {row.get('customer_code')!r} "
                    f"contradicts earlier rows for this order",
                }
            )
            spec["lines"] = []
            spec["invalid"] = True
            continue
        spec["lines"].append((row.get("sku", ""), qty))
    specs = [grouped[ref] for ref in order_of_refs if not grouped[ref].get("invalid")]
    return specs, errors


def _validate_spec(conn: sqlite3.Connection, spec: dict[str, Any]) -> None:
    """Dry-run validation mirroring what order creation will check."""
    reference = require_code(spec["reference"], field="order reference")
    customer_code = require_code(spec["customer_code"], field="customer code")
    customer = conn.execute(
        "SELECT id, status FROM customers WHERE code = ?", (customer_code,)
    ).fetchone()
    if customer is None:
        raise NotFoundError("customer", customer_code)
    if str(customer["status"]) == "closed":
        raise ValidationError(f"customer {customer_code} is closed; no new orders")
    if spec["requested_ship_at"]:
        normalize_ts(spec["requested_ship_at"], field="requested ship time")
    require_int_range(spec["priority"], field="priority", minimum=-100, maximum=100)
    optional_text(spec["carrier"], field="carrier", max_length=100)
    optional_text(spec["note"], field="note")
    if not spec["lines"]:
        raise ValidationError(f"order {reference} has no lines")
    for sku, qty in spec["lines"]:
        normalized = require_code(sku, field="sku")
        product = conn.execute(
            "SELECT status FROM products WHERE customer_id = ? AND sku = ?",
            (int(customer["id"]), normalized),
        ).fetchone()
        if product is None:
            raise NotFoundError("product", normalized)
        if str(product["status"]) != "active":
            raise ValidationError(f"product {normalized} is {product['status']}")
        require_positive_int(qty, field="quantity")
    existing = conn.execute("SELECT id FROM orders WHERE reference = ?", (reference,)).fetchone()
    if existing is not None:
        raise ConflictError(f"order reference {reference} already exists")


def import_orders(
    conn: sqlite3.Connection,
    text: str,
    *,
    feed_format: str = "json",
    on_duplicate: str = "error",
    dry_run: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Import bulk orders from CSV or JSON text. See module docstring."""
    feed_format = require_choice(feed_format, ("json", "csv"), field="format")
    duplicate_policy = require_choice(on_duplicate, DUPLICATE_POLICIES, field="on_duplicate")
    if feed_format == "json":
        specs, errors = _specs_from_json(text)
    else:
        specs, errors = _specs_from_csv(text)
    # One order can carry several parse problems; count it once.
    spec_refs = {str(spec["reference"]) for spec in specs}
    parse_error_count = len({entry["reference"] for entry in errors} - spec_refs)
    created: list[str] = []
    skipped: list[str] = []
    for spec in specs:
        reference_label = str(spec["reference"] or "(missing reference)")
        try:
            if dry_run:
                _validate_spec(conn, spec)
                created.append(require_code(spec["reference"], field="order reference"))
            else:
                order = orders.create_order(
                    conn,
                    customer_code=spec["customer_code"],
                    reference=spec["reference"],
                    requested_ship_at=spec["requested_ship_at"],
                    carrier=spec["carrier"],
                    priority=spec["priority"],
                    note=spec["note"],
                    lines=list(spec["lines"]),
                    actor=actor,
                )
                created.append(str(order["reference"]))
        except ConflictError as exc:
            if duplicate_policy == "skip" and "already exists" in str(exc):
                skipped.append(reference_label)
            else:
                errors.append({"reference": reference_label, "error": str(exc)})
        except FrostlineError as exc:
            errors.append({"reference": reference_label, "error": str(exc)})
    if created and not dry_run:
        with db.transaction(conn):
            audit.record(
                conn,
                actor=actor,
                action="import.orders",
                entity="order",
                detail={
                    "format": feed_format,
                    "created": created,
                    "skipped": skipped,
                    "errors": len(errors),
                },
            )
    return {
        "format": feed_format,
        "dry_run": dry_run,
        "applied": not dry_run,
        "total_orders": len(specs) + parse_error_count,
        "created": created,
        "skipped": skipped,
        "errors": errors,
    }


def import_orders_file(
    conn: sqlite3.Connection,
    path: str | Path,
    *,
    feed_format: str | None = None,
    on_duplicate: str = "error",
    dry_run: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Import orders from a file; format inferred from the suffix."""
    source = Path(path).expanduser()
    if not source.is_file():
        raise ValidationError(f"order feed file not found: {source}")
    feed_format = feed_format or source.suffix.lstrip(".").lower()
    if feed_format not in ("json", "csv"):
        raise ValidationError(
            f"cannot infer order feed format from {source.name!r}; pass format json or csv"
        )
    summary = import_orders(
        conn,
        read_import_file(source),
        feed_format=feed_format,
        on_duplicate=on_duplicate,
        dry_run=dry_run,
        actor=actor,
    )
    summary["path"] = str(source)
    return summary
