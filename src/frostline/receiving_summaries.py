"""Receipt and line summaries: counted/short/over and progress.

Split from :mod:`frostline.receiving_core` (which owns the shared
lookups, validation, and design rules) so each module stays
reviewable; re-exported there so callers see one core module.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.render import row_to_dict


def _line_rows(conn: sqlite3.Connection, receipt_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT rl.*, p.sku AS sku, p.name AS product_name, "
            "p.temp_class AS temp_class, p.unit AS unit, loc.code AS location_code "
            "FROM receipt_lines rl "
            "JOIN products p ON p.id = rl.product_id "
            "LEFT JOIN locations loc ON loc.id = rl.location_id "
            "WHERE rl.receipt_id = ? ORDER BY rl.id",
            (receipt_id,),
        )
    )


def line_summary(row: sqlite3.Row) -> dict[str, Any]:
    """A receipt line as a dict with counted/short/over derived fields."""
    summary = row_to_dict(row)
    expected = int(row["expected_qty"])
    counted = int(row["received_qty"]) + int(row["damaged_qty"])
    summary["counted_qty"] = counted
    summary["short_qty"] = max(expected - counted, 0)
    summary["over_qty"] = max(counted - expected, 0)
    summary["progress_percent"] = round(counted * 100 / expected, 1) if expected else 100.0
    if counted > expected:
        summary["line_status"] = "over"
    elif counted == expected:
        summary["line_status"] = "fulfilled"
    elif counted > 0:
        summary["line_status"] = "partial"
    else:
        summary["line_status"] = "pending"
    return summary


def receipt_summary(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """A receipt dict with its lines, totals, and overall progress.

    Progress counts good plus damaged units against expected: it
    measures how much of the truck has been processed, while the
    totals keep good and damaged separate for billing and claims.
    """
    summary = row_to_dict(row)
    lines = [line_summary(line) for line in _line_rows(conn, int(row["id"]))]
    totals = {
        "expected_qty": sum(int(line["expected_qty"]) for line in lines),
        "received_qty": sum(int(line["received_qty"]) for line in lines),
        "damaged_qty": sum(int(line["damaged_qty"]) for line in lines),
        "counted_qty": sum(int(line["counted_qty"]) for line in lines),
        "short_qty": sum(int(line["short_qty"]) for line in lines),
        "over_qty": sum(int(line["over_qty"]) for line in lines),
    }
    summary["lines"] = lines
    summary["line_count"] = len(lines)
    summary["totals"] = totals
    expected = totals["expected_qty"]
    summary["progress_percent"] = (
        round(totals["counted_qty"] * 100 / expected, 1) if expected else 0.0
    )
    return summary
