"""Reading one cycle count with its lines.

Split from :mod:`frostline.counts` (which owns opening, listing,
and recording counts) so each module stays reviewable; ``counts``
re-exports ``get_count`` and the shared helpers so existing
imports are unchanged.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import fetch_one
from frostline.errors import NotFoundError
from frostline.render import row_to_dict

__all__ = ["get_count"]

_LINE_SELECT = """
SELECT count_lines.*, lots.lot_code AS lot_code, lots.expiry_date AS expiry_date,
       lots.status AS lot_status, products.sku AS sku,
       products.name AS product_name, customers.code AS customer_code
FROM count_lines
JOIN lots ON lots.id = count_lines.lot_id
JOIN products ON products.id = lots.product_id
JOIN customers ON customers.id = products.customer_id
WHERE count_lines.count_id = ?
ORDER BY customers.code, products.sku, lots.lot_code
"""


def _fetch_count(conn: sqlite3.Connection, count_id: int) -> sqlite3.Row:
    row = fetch_one(
        conn,
        "SELECT counts.*, locations.code AS location_code, "
        "locations.kind AS location_kind, locations.chamber_id AS chamber_id "
        "FROM counts JOIN locations ON locations.id = counts.location_id "
        "WHERE counts.id = ?",
        (count_id,),
    )
    if row is None:
        raise NotFoundError("count", count_id)
    return row


def _line_dict(row: sqlite3.Row, *, blind: bool) -> dict[str, Any]:
    counted = row["counted_qty"]
    line: dict[str, Any] = {
        "lot_id": int(row["lot_id"]),
        "lot": f"{row['customer_code']}:{row['sku']}:{row['lot_code']}",
        "lot_code": row["lot_code"],
        "sku": row["sku"],
        "customer_code": row["customer_code"],
        "product_name": row["product_name"],
        "expiry_date": row["expiry_date"],
        "counted_qty": None if counted is None else int(counted),
    }
    if not blind:
        expected = int(row["expected_qty"])
        line["expected_qty"] = expected
        line["variance"] = None if counted is None else int(counted) - expected
    return line


def _summary(lines: list[sqlite3.Row]) -> dict[str, Any]:
    counted_lines = [row for row in lines if row["counted_qty"] is not None]
    variances = [int(row["counted_qty"]) - int(row["expected_qty"]) for row in counted_lines]
    exact = sum(1 for variance in variances if variance == 0)
    return {
        "lines": len(lines),
        "counted_lines": len(counted_lines),
        "uncounted_lines": len(lines) - len(counted_lines),
        "exact_lines": exact,
        "variance_lines": len(counted_lines) - exact,
        "net_variance_units": sum(variances),
        "gross_variance_units": sum(abs(variance) for variance in variances),
        "accuracy_pct": round(100.0 * exact / len(counted_lines), 2) if counted_lines else None,
    }


def get_count(conn: sqlite3.Connection, count_id: int, *, blind: bool = False) -> dict[str, Any]:
    """One count with its lines; ``blind`` hides expected quantities.

    A blind sheet is what the counter carries: lot identities and a
    blank for the counted quantity, with nothing to anchor on.
    """
    count = _fetch_count(conn, count_id)
    lines = conn.execute(_LINE_SELECT, (count_id,)).fetchall()
    result = row_to_dict(count)
    result["blind"] = blind
    result["lines"] = [_line_dict(row, blind=blind) for row in lines]
    if not blind:
        result["summary"] = _summary(lines)
    return result
