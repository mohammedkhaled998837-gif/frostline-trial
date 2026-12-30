"""Receiving queries: lists, dock schedule, discrepancies, putaway.

These are read-only views over the receipts written by
:mod:`frostline.receiving`. They answer the questions a dock
supervisor actually asks: what is expected today, what is late, where
did deliveries disagree with their paperwork, and where should this
pallet go.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import ValidationError
from frostline.receiving_core import RECEIPT_STATUSES
from frostline.render import row_to_dict
from frostline.timeutil import parse_date, today_utc
from frostline.validation import (
    capped_limit,
    require_choice,
    require_code,
    require_int_range,
    where_clause,
)

_LIST_SELECT = """
SELECT r.*, c.code AS customer_code, c.name AS customer_name,
       COUNT(rl.id) AS line_count,
       COALESCE(SUM(rl.expected_qty), 0) AS expected_qty,
       COALESCE(SUM(rl.received_qty), 0) AS received_qty,
       COALESCE(SUM(rl.damaged_qty), 0) AS damaged_qty
FROM receipts r
JOIN customers c ON c.id = r.customer_id
LEFT JOIN receipt_lines rl ON rl.receipt_id = r.id
"""


def _list_row_dict(row: sqlite3.Row) -> dict[str, Any]:
    summary = row_to_dict(row)
    expected = int(row["expected_qty"])
    counted = int(row["received_qty"]) + int(row["damaged_qty"])
    summary["counted_qty"] = counted
    summary["short_qty"] = max(expected - counted, 0)
    summary["over_qty"] = max(counted - expected, 0)
    summary["progress_percent"] = round(counted * 100 / expected, 1) if expected else 0.0
    return summary


def list_receipts(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    status: str | None = None,
    expected_from: str | None = None,
    expected_to: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Receipts with line totals, newest expected first.

    ``expected_from`` / ``expected_to`` are inclusive calendar dates
    matched against the expected arrival date.
    """
    clauses: list[str] = []
    params: list[object] = []
    if customer_code is not None:
        clauses.append("c.code = ?")
        params.append(require_code(customer_code, field="customer"))
    if status is not None:
        clauses.append("r.status = ?")
        params.append(require_choice(status, RECEIPT_STATUSES, field="status"))
    if expected_from is not None:
        clauses.append("date(r.expected_at) >= ?")
        params.append(parse_date(expected_from, field="expected_from").isoformat())
    if expected_to is not None:
        clauses.append("date(r.expected_at) <= ?")
        params.append(parse_date(expected_to, field="expected_to").isoformat())
    if (
        expected_from is not None
        and expected_to is not None
        and parse_date(expected_from, field="expected_from")
        > parse_date(expected_to, field="expected_to")
    ):
        raise ValidationError("expected_from must not be after expected_to")
    where = where_clause(clauses)
    bounded_limit = capped_limit(limit)
    bounded_offset = require_int_range(offset, field="offset", minimum=0, maximum=1_000_000)
    rows = conn.execute(
        f"{_LIST_SELECT} {where} GROUP BY r.id "
        "ORDER BY (r.expected_at = ''), r.expected_at DESC, r.id DESC "
        "LIMIT ? OFFSET ?",
        [*params, bounded_limit, bounded_offset],
    )
    return [_list_row_dict(row) for row in rows]


def dock_schedule(conn: sqlite3.Connection, *, day: str | None = None) -> list[dict[str, Any]]:
    """Open receipts needing dock attention on a day (default: today).

    Includes trucks expected that day, trucks already arrived or being
    unloaded, overdue expectations from earlier days (flagged
    ``overdue``), and open receipts with no expected time at all
    (flagged ``unscheduled``) so nothing silently falls off the board.
    """
    schedule_day = parse_date(day, field="day") if day else today_utc()
    day_text = schedule_day.isoformat()
    rows = conn.execute(
        f"{_LIST_SELECT} "
        "WHERE r.status IN ('expected', 'arrived', 'receiving') "
        "AND (r.expected_at = '' OR date(r.expected_at) <= ? "
        "     OR date(r.arrived_at) = ?) "
        "GROUP BY r.id "
        "ORDER BY (r.expected_at = ''), r.expected_at, r.reference",
        (day_text, day_text),
    )
    schedule: list[dict[str, Any]] = []
    for row in rows:
        entry = _list_row_dict(row)
        expected_at = str(row["expected_at"])
        entry["unscheduled"] = expected_at == ""
        entry["overdue"] = (
            row["status"] == "expected" and expected_at != "" and expected_at[:10] < day_text
        )
        schedule.append(entry)
    return schedule


def discrepancies(conn: sqlite3.Connection, *, start: str, end: str) -> dict[str, Any]:
    """Short, over, and damaged lines on receipts completed in a period.

    Dates are inclusive calendar dates matched against completion.
    Only lines that disagreed with their paperwork are returned, with
    totals for carrier claims and supplier scorecards.
    """
    start_day = parse_date(start, field="start")
    end_day = parse_date(end, field="end")
    if start_day > end_day:
        raise ValidationError("start must not be after end")
    rows = conn.execute(
        "SELECT r.reference, r.completed_at, c.code AS customer_code, "
        "rl.id AS line_id, rl.lot_code, rl.expected_qty, rl.received_qty, "
        "rl.damaged_qty, p.sku, p.unit "
        "FROM receipts r "
        "JOIN customers c ON c.id = r.customer_id "
        "JOIN receipt_lines rl ON rl.receipt_id = r.id "
        "JOIN products p ON p.id = rl.product_id "
        "WHERE r.status = 'completed' "
        "AND date(r.completed_at) BETWEEN ? AND ? "
        "ORDER BY r.completed_at, r.reference, rl.id",
        (start_day.isoformat(), end_day.isoformat()),
    )
    lines: list[dict[str, Any]] = []
    for row in rows:
        expected = int(row["expected_qty"])
        counted = int(row["received_qty"]) + int(row["damaged_qty"])
        entry = row_to_dict(row)
        entry["short_qty"] = max(expected - counted, 0)
        entry["over_qty"] = max(counted - expected, 0)
        if entry["short_qty"] or entry["over_qty"] or int(row["damaged_qty"]):
            lines.append(entry)
    totals = {
        "short_qty": sum(int(line["short_qty"]) for line in lines),
        "over_qty": sum(int(line["over_qty"]) for line in lines),
        "damaged_qty": sum(int(line["damaged_qty"]) for line in lines),
        "line_count": len(lines),
        "receipt_count": len({str(line["reference"]) for line in lines}),
    }
    return {
        "start": start_day.isoformat(),
        "end": end_day.isoformat(),
        "lines": lines,
        "totals": totals,
    }


# Putaway suggestions live in ``receiving_suggestions`` (split for
# size); re-exported here so existing imports keep working unchanged.
from frostline.receiving_suggestions import suggest_putaway as suggest_putaway  # noqa: E402, PLC0414
