"""Order punctuality metrics for SLA evaluation.

Split from ``sla_reports`` at the order-metrics seam; that module
re-exports these helpers so callers keep one import. Dispatch
punctuality is measured against the promised time
(``requested_ship_at``, or creation plus contracted lead hours),
alongside lead-time compliance, fill rate, and OTIF.

A customer with no configured service level has no contracted lead
hours (``lead_hours=None``): only an explicit ``requested_ship_at``
promises anything, so punctuality and OTIF are measured over the
orders that carry one (``promised_orders``) and lead-time compliance
reads ``None`` rather than judging against an invented lead time.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline.render import rows_to_dicts
from frostline.timeutil import now_ts, parse_ts

Connection = sqlite3.Connection
Record = dict[str, Any]


def _bp(numerator: int, denominator: int) -> int | None:
    if denominator <= 0:
        return None
    return numerator * 10000 // denominator


def _order_metrics(
    conn: Connection, customer_id: int, start_ts: str, end_ts: str, lead_hours: int | None
) -> Record:
    dispatched = conn.execute(
        "SELECT o.*, COALESCE(SUM(l.qty_ordered), 0) AS ordered, "
        "COALESCE(SUM(l.qty_shipped), 0) AS shipped_units FROM orders o "
        "LEFT JOIN order_lines l ON l.order_id = o.id "
        "WHERE o.customer_id = ? AND o.status IN ('shipped', 'delivered') "
        "AND o.shipped_at >= ? AND o.shipped_at < ? GROUP BY o.id ORDER BY o.shipped_at",
        (customer_id, start_ts, end_ts),
    ).fetchall()
    on_time = 0
    within_lead = 0
    otif = 0
    promised_orders = 0
    ordered_units = 0
    shipped_units = 0
    late: list[Record] = []
    for row in dispatched:
        shipped_at = parse_ts(str(row["shipped_at"]))
        created_at = parse_ts(str(row["created_at"]))
        promised = (
            parse_ts(str(row["requested_ship_at"]))
            if row["requested_ship_at"]
            else created_at + timedelta(hours=lead_hours)
            if lead_hours is not None
            else None
        )
        full = int(row["shipped_units"]) >= int(row["ordered"])
        if lead_hours is not None:
            within_lead += shipped_at <= created_at + timedelta(hours=lead_hours)
        ordered_units += int(row["ordered"])
        shipped_units += int(row["shipped_units"])
        if promised is None:
            # No promised time and no contracted lead: nothing to
            # judge this order's punctuality against.
            continue
        promised_orders += 1
        is_on_time = shipped_at <= promised
        on_time += is_on_time
        otif += is_on_time and full
        if not is_on_time:
            late.append(
                {
                    "reference": str(row["reference"]),
                    "promised_at": promised.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "shipped_at": str(row["shipped_at"]),
                    "late_minutes": int((shipped_at - promised).total_seconds() // 60),
                }
            )
    horizon = min(end_ts, now_ts())
    late_open = conn.execute(
        "SELECT reference, status, requested_ship_at FROM orders "
        "WHERE customer_id = ? AND status IN ('confirmed', 'picking', 'packed') "
        "AND requested_ship_at <> '' AND requested_ship_at >= ? "
        "AND requested_ship_at < ? ORDER BY requested_ship_at",
        (customer_id, start_ts, horizon),
    ).fetchall()
    count = len(dispatched)
    return {
        "dispatched_orders": count,
        "promised_orders": promised_orders,
        "on_time_orders": on_time,
        "on_time_bp": _bp(on_time, promised_orders),
        "within_lead_orders": within_lead if lead_hours is not None else None,
        "within_lead_bp": _bp(within_lead, count) if lead_hours is not None else None,
        "otif_orders": otif,
        "otif_bp": _bp(otif, promised_orders),
        "ordered_units": ordered_units,
        "shipped_units": shipped_units,
        "fill_rate_bp": _bp(shipped_units, ordered_units),
        "late_orders": late,
        "late_open_orders": rows_to_dicts(list(late_open)),
    }
