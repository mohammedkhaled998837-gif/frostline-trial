"""Read-only operational reports over the warehouse database.

Reports never mutate state. They answer the questions a cold-storage
operator asks at the start of a shift (what is full, what is expiring,
what is out of temperature, what is owed) and the questions a customer
asks at the end of a month (what of mine are you holding, and where).

Conventions used throughout:

- Percentages are rounded to two decimals and are ``None`` when the
  denominator is zero, so "no capacity configured" never reads as 0%.
- A location with ``capacity_units = 0`` is uncapacitated (bulk floor
  space, a dock). Its units are reported separately and never enter a
  utilization denominator.
- Money stays in integer cents, with a formatted string alongside.

This module holds the dashboard snapshot report. Holdings reports
(occupancy, valuation) live in :mod:`frostline.reports_holdings`;
period and detail reports (temperature compliance, throughput,
customer statements, audit entries) live in
:mod:`frostline.reports_periods`. Both are re-exported here so
callers keep one entry point; shared helpers live in
:mod:`frostline.reports_common`.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.money import format_money
from frostline.render import rows_to_dicts
from frostline.reports_common import _counts_by_status, _percent, _scalar
from frostline.reports_periods import (
    MAX_THROUGHPUT_DAYS,
    audit_entries,
    customer_statement,
    temperature_compliance,
    throughput,
)
from frostline.timeutil import now_ts, today_utc

OPEN_ORDER_STATUSES = ("draft", "confirmed", "picking", "packed")
UNPAID_INVOICE_STATUSES = ("issued", "overdue")

__all__ = [
    "MAX_THROUGHPUT_DAYS",
    "OPEN_ORDER_STATUSES",
    "UNPAID_INVOICE_STATUSES",
    "audit_entries",
    "customer_statement",
    "dashboard",
    "inventory_valuation",
    "occupancy_by_chamber",
    "temperature_compliance",
    "throughput",
]


def dashboard(
    conn: sqlite3.Connection,
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """One-screen summary of the whole site as of ``today`` (UTC)."""
    day = today or today_utc()
    horizon = day + timedelta(days=30)

    capacity = _scalar(
        conn,
        "SELECT SUM(capacity_units) FROM locations WHERE status = 'active' AND capacity_units > 0",
    )
    used_capacitated = _scalar(
        conn,
        "SELECT SUM(s.qty_units) FROM stock s "
        "JOIN locations l ON l.id = s.location_id "
        "WHERE l.status = 'active' AND l.capacity_units > 0",
    )
    units_on_hand = _scalar(conn, "SELECT SUM(qty_units) FROM stock")
    units_reserved = _scalar(conn, "SELECT SUM(reserved_units) FROM stock")

    expiring = conn.execute(
        "SELECT COUNT(DISTINCT lo.id) AS lots, COALESCE(SUM(s.qty_units), 0) AS units "
        "FROM lots lo JOIN stock s ON s.lot_id = lo.id AND s.qty_units > 0 "
        "WHERE lo.status = 'available' AND lo.expiry_date != '' "
        "AND lo.expiry_date >= ? AND lo.expiry_date <= ?",
        (day.isoformat(), horizon.isoformat()),
    ).fetchone()
    expired = conn.execute(
        "SELECT COUNT(DISTINCT lo.id) AS lots, COALESCE(SUM(s.qty_units), 0) AS units "
        "FROM lots lo JOIN stock s ON s.lot_id = lo.id AND s.qty_units > 0 "
        "WHERE lo.expiry_date != '' AND lo.expiry_date < ? AND lo.status != 'depleted'",
        (day.isoformat(),),
    ).fetchone()

    orders_by_status = _counts_by_status(
        conn,
        "orders",
        ("draft", "confirmed", "picking", "packed", "shipped", "delivered", "cancelled"),
    )
    receipts_today = rows_to_dicts(
        list(
            conn.execute(
                "SELECT r.reference, r.status, r.expected_at, r.dock_door, "
                "c.code AS customer_code FROM receipts r "
                "JOIN customers c ON c.id = r.customer_id "
                "WHERE substr(r.expected_at, 1, 10) = ? "
                "AND r.status IN ('expected', 'arrived', 'receiving') "
                "ORDER BY r.expected_at, r.reference",
                (day.isoformat(),),
            )
        )
    )
    unpaid = conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(total_cents - paid_cents), 0) AS cents "
        "FROM invoices WHERE status IN ('issued', 'overdue')"
    ).fetchone()
    # Overdue follows the due date, not the stored status alone: an
    # issued invoice past due belongs in the morning total before
    # the nightly sweep marks it, and stays there after it.
    overdue_cents = _scalar(
        conn,
        "SELECT SUM(total_cents - paid_cents) FROM invoices "
        "WHERE total_cents > paid_cents AND (status = 'overdue' "
        "OR (status = 'issued' AND due_at != '' AND due_at < ?))",
        (day.isoformat(),),
    )

    def count(sql: str, params: tuple[object, ...] = ()) -> int:
        return _scalar(conn, sql, params)

    return {
        "generated_at": now_ts(),
        "date": day.isoformat(),
        "chambers_by_status": _counts_by_status(
            conn, "chambers", ("active", "maintenance", "decommissioned")
        ),
        "open_excursions": count("SELECT COUNT(*) FROM excursions WHERE status = 'open'"),
        "unresolved_excursions": count(
            "SELECT COUNT(*) FROM excursions WHERE status IN ('open', 'acknowledged')"
        ),
        "critical_excursions": count(
            "SELECT COUNT(*) FROM excursions WHERE severity = 'critical' "
            "AND status IN ('open', 'acknowledged')"
        ),
        "faulty_sensors": count("SELECT COUNT(*) FROM sensors WHERE status = 'faulty'"),
        "calibration_overdue_sensors": count(
            "SELECT COUNT(*) FROM sensors WHERE status = 'active' "
            "AND calibration_due_at != '' AND substr(calibration_due_at, 1, 10) < ?",
            (day.isoformat(),),
        ),
        "locations_total": count("SELECT COUNT(*) FROM locations"),
        "capacity_units": capacity,
        "used_capacity_units": used_capacitated,
        "occupancy_percent": _percent(used_capacitated, capacity),
        "customers_by_status": _counts_by_status(
            conn, "customers", ("active", "suspended", "closed")
        ),
        "units_on_hand": units_on_hand,
        "units_reserved": units_reserved,
        "units_available": units_on_hand - units_reserved,
        "lots_expiring_30d": int(expiring["lots"]),
        "units_expiring_30d": int(expiring["units"]),
        "expired_lots_with_stock": int(expired["lots"]),
        "expired_units_with_stock": int(expired["units"]),
        "orders_by_status": orders_by_status,
        "open_orders": sum(orders_by_status[s] for s in OPEN_ORDER_STATUSES),
        "receipts_expected_today": receipts_today,
        "unpaid_invoices": int(unpaid["n"]),
        "unpaid_total_cents": int(unpaid["cents"]),
        "unpaid_total": format_money(int(unpaid["cents"])),
        "overdue_total_cents": overdue_cents,
        "overdue_total": format_money(overdue_cents),
    }


# Holdings reports live in reports_holdings (split for size);
# re-exported here so ``reports.occupancy_by_chamber`` and friends
# keep working.
from frostline.reports_holdings import (  # noqa: E402
    _valuation_group,  # noqa: F401
    inventory_valuation,
    occupancy_by_chamber,
)
