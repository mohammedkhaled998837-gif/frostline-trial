"""Warning findings for the ``doctor`` health check.

Operations-need-attention checks split out of
:mod:`frostline.backup_doctor` (integrity, schema, and the error
checks stay there); ``doctor`` calls :func:`_warning_findings` at
the point these checks always ran, so finding order is unchanged.
Every check is skipped when its tables are absent, so an older
database still gets a report instead of a crash.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import _codes, _count
from frostline.timeutil import format_ts


def _warning_findings(
    conn: sqlite3.Connection,
    add: Any,
    findings: list[dict[str, Any]],
    *,
    today: str,
    moment: datetime,
    cutoff_24h: str,
    cutoff_48h: str,
) -> None:
    """Warning-severity findings: operations need attention."""
    expired_lots = _count(
        conn,
        "SELECT COUNT(DISTINCT lo.id) FROM lots lo "
        "JOIN stock s ON s.lot_id = lo.id AND s.qty_units > 0 "
        "WHERE lo.status = 'available' AND lo.expiry_date != '' AND lo.expiry_date < ?",
        (today,),
    )
    add(
        "warning",
        "expired_lots_available",
        "expired lots still marked available and holding stock",
        expired_lots,
    )
    add(
        "warning",
        "excursion_open_over_24h",
        "excursions open for more than 24 hours",
        _count(
            conn,
            "SELECT COUNT(*) FROM excursions WHERE status = 'open' AND started_at < ?",
            (cutoff_24h,),
        ),
    )

    silent = _codes(
        conn,
        "SELECT code FROM sensors s WHERE s.status = 'active' AND s.created_at < ? "
        "AND NOT EXISTS (SELECT 1 FROM readings r WHERE r.sensor_id = s.id "
        "AND r.recorded_at >= ?) ORDER BY code",
        (cutoff_24h, cutoff_24h),
    )
    if silent:
        findings.append(
            {
                "severity": "warning",
                "check": "sensor_silent_24h",
                "message": "active sensors with no reading in 24 hours: " + ", ".join(silent),
                "count": _count(
                    conn,
                    "SELECT COUNT(*) FROM sensors s WHERE s.status = 'active' "
                    "AND s.created_at < ? AND NOT EXISTS (SELECT 1 FROM readings r "
                    "WHERE r.sensor_id = s.id AND r.recorded_at >= ?)",
                    (cutoff_24h, cutoff_24h),
                ),
            }
        )
    add(
        "warning",
        "sensor_faulty",
        "sensors marked faulty",
        _count(conn, "SELECT COUNT(*) FROM sensors WHERE status = 'faulty'"),
    )
    add(
        "warning",
        "calibration_overdue",
        "active sensors past their calibration due date",
        _count(
            conn,
            "SELECT COUNT(*) FROM sensors WHERE status = 'active' "
            "AND calibration_due_at != '' AND substr(calibration_due_at, 1, 10) < ?",
            (today,),
        ),
    )
    add(
        "warning",
        "invoice_past_due_unmarked",
        "issued invoices past their due date but not marked overdue",
        _count(
            conn,
            "SELECT COUNT(*) FROM invoices WHERE status = 'issued' "
            "AND due_at != '' AND substr(due_at, 1, 10) < ? "
            "AND paid_cents < total_cents",
            (today,),
        ),
    )
    add(
        "warning",
        "invoice_overdue",
        "invoices marked overdue and unpaid",
        _count(
            conn,
            "SELECT COUNT(*) FROM invoices WHERE status = 'overdue' AND paid_cents < total_cents",
        ),
    )
    # Orders carry no picking-started timestamp; created_at is the proxy.
    add(
        "warning",
        "order_stuck_picking",
        "orders in picking whose creation was over 48 hours ago",
        _count(
            conn,
            "SELECT COUNT(*) FROM orders WHERE status = 'picking' AND created_at < ?",
            (cutoff_48h,),
        ),
    )
    add(
        "warning",
        "stock_in_unavailable_location",
        "stock rows in blocked or decommissioned locations",
        _count(
            conn,
            "SELECT COUNT(*) FROM stock s JOIN locations l ON l.id = s.location_id "
            "WHERE s.qty_units > 0 AND l.status != 'active'",
        ),
    )
    add(
        "warning",
        "open_orders_for_inactive_customer",
        "open orders belonging to suspended or closed customers",
        _count(
            conn,
            "SELECT COUNT(*) FROM orders o JOIN customers c ON c.id = o.customer_id "
            "WHERE c.status != 'active' "
            "AND o.status IN ('draft', 'confirmed', 'picking', 'packed')",
        ),
    )
    add(
        "warning",
        "receipt_overdue",
        "receipts still expected after their expected time",
        _count(
            conn,
            "SELECT COUNT(*) FROM receipts WHERE status = 'expected' "
            "AND expected_at != '' AND expected_at < ?",
            (format_ts(moment),),
        ),
    )
