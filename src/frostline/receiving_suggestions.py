"""Putaway suggestions for receipt lines.

Ranking locations for a receipt line's product, split out of
:mod:`frostline.receiving_reports` (which re-exports
``suggest_putaway``) so the receiving queries stay readable.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.catalog_temperature import parse_allowed_chamber_kinds
from frostline.errors import ValidationError
from frostline.receiving_core import line_row, receipt_row
from frostline.render import row_to_dict
from frostline.validation import capped_limit


def suggest_putaway(
    conn: sqlite3.Connection,
    *,
    reference: str,
    line_id: int,
    qty: int | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Rank putaway locations for a receipt line's product.

    Only active pallet/shelf/bulk locations in active chambers of a
    kind the operator stated for the product are considered; a
    product with no stated kinds is refused, naming the choice,
    instead of being matched by a built-in table. Locations
    already holding the same lot rank first, then the same product
    (consolidation keeps FEFO picking simple), then by free space
    descending. A capacity of 0 means unrated/unlimited: such
    locations report ``free_units`` as ``None`` and rank after rated
    locations with room, so rated space is used predictably first.
    When ``qty`` is given, rated locations without room for it are
    excluded.
    """
    if qty is not None and qty <= 0:
        raise ValidationError(f"qty must be greater than zero, got {qty}")
    bounded_limit = capped_limit(limit, maximum=50)
    receipt = receipt_row(conn, reference)
    line = line_row(conn, int(receipt["id"]), line_id)
    allowed_kinds = parse_allowed_chamber_kinds(line["allowed_chamber_kinds"])
    if not allowed_kinds:
        raise ValidationError(
            f"product {line['sku']} has no operator-stated allowed chamber "
            "kinds; state them on the product (from the product "
            "specification) before putaway"
        )
    rows = conn.execute(
        "SELECT l.code AS location_code, l.kind, l.capacity_units, "
        "c.code AS chamber_code, c.kind AS chamber_kind, "
        "COALESCE(SUM(s.qty_units), 0) AS used_units, "
        "COALESCE(SUM(CASE WHEN s.lot_id IN "
        "  (SELECT id FROM lots WHERE product_id = ? AND lot_code = ?) "
        "  THEN s.qty_units ELSE 0 END), 0) AS same_lot_units, "
        "COALESCE(SUM(CASE WHEN s.lot_id IN "
        "  (SELECT id FROM lots WHERE product_id = ?) "
        "  THEN s.qty_units ELSE 0 END), 0) AS same_product_units "
        "FROM locations l "
        "JOIN chambers c ON c.id = l.chamber_id "
        "LEFT JOIN stock s ON s.location_id = l.id "
        "WHERE l.status = 'active' AND c.status = 'active' "
        "AND l.kind IN ('pallet', 'shelf', 'bulk') "
        "GROUP BY l.id",
        (
            int(line["product_id"]),
            str(line["lot_code"]),
            int(line["product_id"]),
        ),
    )
    suggestions: list[dict[str, Any]] = []
    for row in rows:
        if str(row["chamber_kind"]) not in allowed_kinds:
            continue
        entry = row_to_dict(row)
        capacity = int(row["capacity_units"])
        used = int(row["used_units"])
        entry["unlimited"] = capacity == 0
        entry["free_units"] = None if capacity == 0 else capacity - used
        entry["fits_qty"] = None if qty is None else capacity == 0 or capacity - used >= qty
        if qty is not None and capacity > 0 and capacity - used < qty:
            continue
        suggestions.append(entry)

    def rank(entry: dict[str, Any]) -> tuple[int, int, int, int, str]:
        free = entry["free_units"]
        return (
            0 if int(entry["same_lot_units"]) > 0 else 1,
            0 if int(entry["same_product_units"]) > 0 else 1,
            1 if free is None else 0,
            -(free if isinstance(free, int) else 0),
            str(entry["location_code"]),
        )

    suggestions.sort(key=rank)
    return suggestions[:bounded_limit]
