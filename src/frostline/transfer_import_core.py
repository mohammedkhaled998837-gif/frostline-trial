"""CSV import columns, header validation, and the per-row runner.

Split out of ``transfer`` for size; that module keeps the
import entry points and re-exports these names, so callers see
one transfer module.
"""

from __future__ import annotations

import csv
import sqlite3
from collections.abc import Sequence
from typing import Any

from frostline.errors import FrostlineError, ValidationError
from frostline.transfer_rows import _ROW_IMPORTERS, _import_stock

IMPORT_ENTITIES = ("customers", "products", "locations", "readings", "stock")

_IMPORT_COLUMNS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # entity -> (required columns, optional columns)
    "customers": (
        ("code", "name"),
        ("email", "phone", "billing_terms_days", "credit_limit_cents", "status", "created_at"),
    ),
    "products": (
        ("customer_code", "sku", "name"),
        (
            "unit",
            "temp_class",
            "allowed_chamber_kinds",
            "shelf_life_days",
            "weight_grams",
            "status",
            "created_at",
        ),
    ),
    "locations": (
        ("code", "chamber_code"),
        ("aisle", "rack", "level", "position", "kind", "capacity_units", "status", "created_at"),
    ),
    "readings": (("sensor_code", "recorded_at"), ("temp_c", "temp_milli")),
    "stock": (
        ("customer_code", "sku", "lot_code", "location_code", "qty_units"),
        ("expiry_date",),
    ),
}


def _validate_header(entity: str, fieldnames: Sequence[str] | None) -> list[str]:
    required, optional = _IMPORT_COLUMNS[entity]
    expected = required + optional
    if not fieldnames:
        raise ValidationError(
            f"{entity} import is empty; expected header columns: {', '.join(expected)}"
        )
    header = [name.strip().lower() for name in fieldnames if name and name.strip()]
    duplicates = sorted({name for name in header if header.count(name) > 1})
    if duplicates:
        # DictReader would silently keep only the last duplicate
        # column, discarding data the file appears to carry.
        raise ValidationError(
            f"invalid {entity} header (duplicate columns: {', '.join(duplicates)}); "
            f"expected columns: {', '.join(expected)}"
        )
    unknown = [name for name in header if name not in expected]
    missing = [name for name in required if name not in header]
    if unknown or missing:
        problems = []
        if missing:
            problems.append(f"missing required columns: {', '.join(missing)}")
        if unknown:
            problems.append(f"unknown columns: {', '.join(unknown)}")
        raise ValidationError(
            f"invalid {entity} header ({'; '.join(problems)}); "
            f"expected columns: {', '.join(expected)}"
        )
    return header


def _stock_row_identity(row: dict[str, str]) -> tuple[tuple[str, ...], str, str]:
    """Identity of a stock row within one file: lot at a location.

    Codes compare case-insensitively, matching how the row importer
    stores them. Quantity and expiry are returned separately so a
    repeat can be judged identical or conflicting.
    """
    identity = tuple(
        row.get(name, "").strip().upper()
        for name in ("customer_code", "sku", "lot_code", "location_code")
    )
    qty = row.get("qty_units", "").strip()
    if qty.isdigit():
        qty = str(int(qty))
    return identity, qty, row.get("expiry_date", "").strip()


def _stock_repeat_error(
    seen: dict[tuple[str, ...], tuple[int, str, str]], row: dict[str, str]
) -> str | None:
    """Error text when a stock row repeats a lot/location in the file.

    Stock entry is additive, so a repeated row would silently
    double the quantity. A repeat is always an error, never a merge:
    the operator fixes the file (one row per lot and location, with
    the full quantity) and imports again.
    """
    identity, qty, expiry = _stock_row_identity(row)
    previous = seen.get(identity)
    if previous is None:
        return None
    first_row, first_qty, first_expiry = previous
    lot_code = identity[2]
    if qty == first_qty and expiry == first_expiry:
        return (
            f"duplicate stock row: lot {lot_code} at {identity[3]} repeats "
            f"row {first_row} exactly; importing both would double-count "
            "the quantity, so remove the repeated row"
        )
    return (
        f"lot {lot_code} at {identity[3]} is already listed on row "
        f"{first_row} (qty_units {first_qty}, expiry_date "
        f"{first_expiry or 'blank'}); this row says qty_units {qty}, "
        f"expiry_date {expiry or 'blank'} -- combine them into one row "
        "with the full quantity"
    )


def _run_rows(
    conn: sqlite3.Connection,
    entity: str,
    reader: csv.DictReader[str],
    header: list[str],
    *,
    actor: str | None,
    skip_errors: bool,
    summary: dict[str, Any],
    entry_kind: str = "",
    reference: str = "",
    charge_receiving: bool = False,
) -> None:
    """Apply rows under per-row savepoints, recording outcomes."""
    # Stock rows already applied from this file, for repeat detection.
    # Only successful rows register: a row that failed on its own
    # merits must not turn its corrected twin into a "duplicate".
    seen_stock: dict[tuple[str, ...], tuple[int, str, str]] = {}
    # Lots this file leaves without an expiry date, by identity, so
    # the summary can warn about them (a blank date cell may be an
    # accident; undated lots themselves are allowed).
    undated_lots: set[tuple[str, str, str]] = set()
    for line_number, raw in enumerate(reader, start=2):
        keep_going = _apply_row(
            conn,
            entity,
            raw,
            header,
            line_number,
            actor=actor,
            skip_errors=skip_errors,
            summary=summary,
            seen_stock=seen_stock,
            undated_lots=undated_lots,
            entry_kind=entry_kind,
            reference=reference,
            charge_receiving=charge_receiving,
        )
        if not keep_going:
            break
    if entity == "stock":
        summary["undated_lots"] = len(undated_lots)


def _apply_row(
    conn: sqlite3.Connection,
    entity: str,
    raw: dict[str | None, str | list[str] | None],
    header: list[str],
    line_number: int,
    *,
    actor: str | None,
    skip_errors: bool,
    summary: dict[str, Any],
    seen_stock: dict[tuple[str, ...], tuple[int, str, str]],
    undated_lots: set[tuple[str, str, str]],
    entry_kind: str,
    reference: str,
    charge_receiving: bool,
) -> bool:
    """Apply one CSV row; False means stop (error without skip mode)."""
    extra = raw.get(None)
    if extra and any(str(value).strip() for value in extra):
        summary["total_rows"] += 1
        summary["errors"].append(
            {
                "row": line_number,
                "error": "row has more fields than the header; "
                "extra values would be silently discarded",
            }
        )
        return skip_errors
    lowered = {
        key.strip().lower(): (value if isinstance(value, str) else "")
        for key, value in raw.items()
        if key and key.strip()
    }
    row = {name: lowered.get(name, "") for name in header}
    if not any(value.strip() for value in row.values()):
        return True
    summary["total_rows"] += 1
    if entity == "stock":
        repeat = _stock_repeat_error(seen_stock, row)
        if repeat is not None:
            summary["errors"].append({"row": line_number, "error": repeat})
            return skip_errors
    conn.execute("SAVEPOINT frostline_import_row")
    try:
        if entity == "stock":
            outcome = _import_stock(
                conn,
                row,
                actor,
                entry_kind=entry_kind,
                reference=reference,
                charge_receiving=charge_receiving,
            )
        else:
            outcome = _ROW_IMPORTERS[entity](conn, row)
    except (FrostlineError, sqlite3.Error) as exc:
        # Per-row reporting is the contract for expected
        # failures: typed refusals and database rejections
        # name the row; anything else is an importer bug and
        # propagates after the row is rolled back.
        conn.execute("ROLLBACK TO frostline_import_row")
        conn.execute("RELEASE frostline_import_row")
        summary["errors"].append({"row": line_number, "error": str(exc)})
        return skip_errors
    except BaseException:
        conn.execute("ROLLBACK TO frostline_import_row")
        conn.execute("RELEASE frostline_import_row")
        raise
    conn.execute("RELEASE frostline_import_row")
    summary[outcome] += 1
    if entity == "stock":
        identity, qty, expiry = _stock_row_identity(row)
        seen_stock[identity] = (line_number, qty, expiry)
        _track_undated_lot(conn, identity, expiry, undated_lots)
    return True


def _track_undated_lot(
    conn: sqlite3.Connection,
    identity: tuple[str, ...],
    expiry: str,
    undated_lots: set[tuple[str, str, str]],
) -> None:
    """Record whether an applied stock row leaves its lot undated.

    Judged on the lot as stored, not the cell alone: a blank cell
    adding to a lot that already has a date leaves it dated, and a
    later row in the same file may fill a blank in.
    """
    lot_identity = (identity[0], identity[1], identity[2])
    if expiry:
        undated_lots.discard(lot_identity)
        return
    stored = conn.execute(
        "SELECT l.expiry_date FROM lots l "
        "JOIN products p ON p.id = l.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "WHERE c.code = ? AND p.sku = ? AND l.lot_code = ?",
        lot_identity,
    ).fetchone()
    if stored is not None and not str(stored[0]).strip():
        undated_lots.add(lot_identity)
