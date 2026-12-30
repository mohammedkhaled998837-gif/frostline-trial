"""Order queries and reports: listing, overdue work, fill rate."""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.errors import ValidationError
from frostline.orders import ORDER_STATUSES, _customer_by_code
from frostline.render import row_to_dict
from frostline.timeutil import normalize_ts, now_ts, parse_date, parse_ts
from frostline.validation import (
    pagination_params,
    require_choice,
    where_clause,
)

_SUMMARY_SQL = (
    "SELECT o.id, o.reference, o.status, o.requested_ship_at, o.shipped_at, "
    "o.carrier, o.tracking, o.priority, o.created_at, "
    "c.code AS customer_code, c.name AS customer_name, "
    "COALESCE(SUM(ol.qty_ordered), 0) AS qty_ordered, "
    "COALESCE(SUM(ol.qty_picked), 0) AS qty_picked, "
    "COALESCE(SUM(ol.qty_shipped), 0) AS qty_shipped, "
    "COUNT(ol.id) AS line_count "
    "FROM orders o "
    "JOIN customers c ON c.id = o.customer_id "
    "LEFT JOIN order_lines ol ON ol.order_id = o.id "
)


def list_orders(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    status: str | None = None,
    ship_from: str | None = None,
    ship_to: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Orders by priority, then earliest requested ship time.

    ``ship_from``/``ship_to`` bound ``requested_ship_at`` inclusively
    and accept dates or timestamps. Orders with no requested ship time
    sort after dated ones at the same priority.
    """
    clauses: list[str] = []
    params: list[object] = []
    if customer_code is not None:
        customer = _customer_by_code(conn, customer_code)
        clauses.append("o.customer_id = ?")
        params.append(customer["id"])
    if status is not None:
        clauses.append("o.status = ?")
        params.append(require_choice(status, ORDER_STATUSES, field="status"))
    if ship_from is not None:
        clauses.append("o.requested_ship_at >= ?")
        params.append(normalize_ts(ship_from, field="ship from"))
    if ship_to is not None:
        clauses.append("o.requested_ship_at != '' AND o.requested_ship_at <= ?")
        params.append(normalize_ts(ship_to, field="ship to"))
    where = where_clause(clauses)
    params.extend(pagination_params(limit, offset))
    rows = conn.execute(
        f"{_SUMMARY_SQL} {where} GROUP BY o.id "
        "ORDER BY o.priority DESC, "
        "CASE WHEN o.requested_ship_at = '' THEN 1 ELSE 0 END, "
        "o.requested_ship_at, o.id LIMIT ? OFFSET ?",
        params,
    )
    return [row_to_dict(row) for row in rows]


def overdue_orders(
    conn: sqlite3.Connection,
    *,
    as_of: str | None = None,
    customer_code: str | None = None,
) -> list[dict[str, Any]]:
    """Confirmed or picking orders past their requested ship time.

    Each row carries ``hours_overdue`` so the dock can triage the
    worst slips first; results are ordered most overdue first.
    """
    moment = normalize_ts(as_of, field="as of") if as_of else now_ts()
    clauses = [
        "o.status IN ('confirmed', 'picking')",
        "o.requested_ship_at != ''",
        "o.requested_ship_at < ?",
    ]
    params: list[object] = [moment]
    if customer_code is not None:
        customer = _customer_by_code(conn, customer_code)
        clauses.append("o.customer_id = ?")
        params.append(customer["id"])
    rows = conn.execute(
        f"{_SUMMARY_SQL} WHERE {' AND '.join(clauses)} GROUP BY o.id "
        "ORDER BY o.requested_ship_at, o.priority DESC",
        params,
    )
    result: list[dict[str, Any]] = []
    moment_dt = parse_ts(moment)
    for row in rows:
        entry = row_to_dict(row)
        delta = moment_dt - parse_ts(str(row["requested_ship_at"]))
        entry["hours_overdue"] = round(delta.total_seconds() / 3600, 1)
        result.append(entry)
    return result


def fill_rate(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    period_start: str | date | None = None,
    period_end: str | date | None = None,
) -> list[dict[str, Any]]:
    """Ordered vs shipped units per customer for shipped orders.

    The period bounds ``shipped_at`` by calendar date, inclusive on
    both ends. Only shipped/delivered orders count: a draft is not a
    service failure yet. ``fill_rate_pct`` is shipped/ordered as a
    percentage, or ``None`` when nothing shipped in the period.
    """
    start = _period_date(period_start, field="period start")
    end = _period_date(period_end, field="period end")
    if start is not None and end is not None and end < start:
        raise ValidationError(f"period end {end} is before period start {start}")
    clauses = ["o.status IN ('shipped', 'delivered')", "o.shipped_at != ''"]
    params: list[object] = []
    if customer_code is not None:
        customer = _customer_by_code(conn, customer_code)
        clauses.append("o.customer_id = ?")
        params.append(customer["id"])
    if start is not None:
        clauses.append("substr(o.shipped_at, 1, 10) >= ?")
        params.append(start.isoformat())
    if end is not None:
        clauses.append("substr(o.shipped_at, 1, 10) <= ?")
        params.append(end.isoformat())
    rows = conn.execute(
        "SELECT c.code AS customer_code, c.name AS customer_name, "  # noqa: S608
        "COUNT(DISTINCT o.id) AS order_count, "
        "COALESCE(SUM(ol.qty_ordered), 0) AS qty_ordered, "
        "COALESCE(SUM(ol.qty_shipped), 0) AS qty_shipped "
        "FROM orders o "
        "JOIN customers c ON c.id = o.customer_id "
        "LEFT JOIN order_lines ol ON ol.order_id = o.id "
        f"WHERE {' AND '.join(clauses)} "
        "GROUP BY c.id ORDER BY c.code",
        params,
    )
    result: list[dict[str, Any]] = []
    for row in rows:
        entry = row_to_dict(row)
        ordered = int(row["qty_ordered"])
        shipped = int(row["qty_shipped"])
        entry["qty_short"] = ordered - shipped
        entry["fill_rate_pct"] = round(100.0 * shipped / ordered, 2) if ordered else None
        result.append(entry)
    if customer_code is not None and not result:
        customer = _customer_by_code(conn, customer_code)
        result.append(
            {
                "customer_code": customer["code"],
                "customer_name": customer["name"],
                "order_count": 0,
                "qty_ordered": 0,
                "qty_shipped": 0,
                "qty_short": 0,
                "fill_rate_pct": None,
            }
        )
    return result


def _period_date(value: str | date | None, *, field: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return parse_date(value, field=field)
