"""Operations findings for ``doctor`` (mapping, purchasing,
cross-dock).

Split out of :mod:`frostline.backup_doctor_ops` alongside the
earlier operations findings: every check is skipped when its
tables are absent, so older databases still get a report. Errors
mean the data itself is inconsistent (a completed study without
reading coverage, order-line receipt totals that disagree with
the receipt ledger, flow counters that promise more than was
staged); warnings mean operations need attention (overdue
calibrations, supplier invoices past due, cross-dock dwell past
its lane SLA).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _findings_context, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what overdue means.
CALIBRATION_DUE_SQL = (
    "SELECT COUNT(*) FROM sensor_calibration_plans p "
    "JOIN sensors s ON s.id = p.sensor_id "
    "WHERE p.active = 1 AND s.status != 'retired' "
    "AND (s.calibration_due_at = '' OR s.calibration_due_at < ?)"
)
SUPPLIER_INVOICE_OVERDUE_SQL = (
    "SELECT COUNT(*) FROM supplier_invoices i "
    "WHERE i.voided_at = '' AND i.due_at < ? AND "
    "(SELECT COALESCE(SUM(qty * unit_cents), 0) "
    "FROM supplier_invoice_lines WHERE supplier_invoice_id = i.id) > "
    "(SELECT COALESCE(SUM(amount_cents), 0) FROM supplier_payments "
    "WHERE supplier_invoice_id = i.id)"
)


def ops4_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Mapping, purchasing, and cross-dock findings."""

    check, now, today = _findings_context(conn, add, moment)
    if _table_exists(conn, "mapping_studies"):
        check(
            "error",
            "mapping_study_incoherent",
            "mapping studies whose status, stamps, verdict, or window disagree",
            "SELECT COUNT(*) FROM mapping_studies WHERE "
            "window_end <= window_start "
            "OR (status = 'draft' AND (started_at != '' OR completed_at != '' "
            "OR cancelled_at != '' OR verdict != '')) "
            "OR (status = 'running' AND (started_at = '' OR completed_at != '' "
            "OR cancelled_at != '' OR verdict != '')) "
            "OR (status = 'completed' AND (started_at = '' OR completed_at = '' "
            "OR cancelled_at != '' OR verdict = '')) "
            "OR (status = 'cancelled' AND (cancelled_at = '' "
            "OR completed_at != '' OR verdict != ''))",
        )
        check(
            "error",
            "mapping_reading_incoherent",
            "mapping readings outside their study window, or placements "
            "naming a sensor from another chamber",
            "SELECT (SELECT COUNT(*) FROM mapping_readings r "
            "JOIN mapping_studies s ON s.id = r.study_id "
            "WHERE r.recorded_at < s.window_start "
            "OR r.recorded_at > s.window_end) "
            "+ (SELECT COUNT(*) FROM mapping_placements p "
            "JOIN mapping_studies s ON s.id = p.study_id "
            "JOIN sensors se ON se.id = p.sensor_id "
            "WHERE se.chamber_id != s.chamber_id)",
        )
        check(
            "error",
            "mapping_completed_coverage",
            "completed mapping studies without placement reading coverage",
            "SELECT COUNT(*) FROM mapping_studies s "
            "WHERE s.status = 'completed' AND ("
            "NOT EXISTS (SELECT 1 FROM mapping_placements p "
            "WHERE p.study_id = s.id) "
            "OR EXISTS (SELECT 1 FROM mapping_placements p "
            "WHERE p.study_id = s.id AND "
            "(SELECT COUNT(*) FROM mapping_readings r "
            "WHERE r.placement_id = p.id) < s.min_readings))",
        )
        check(
            "error",
            "calibration_certificate_incoherent",
            "calibration certificates whose result or due date disagrees "
            "with their errors, tolerance, or interval",
            "SELECT COUNT(*) FROM sensor_calibrations WHERE "
            "CAST(julianday(due_at) - julianday(calibrated_at) AS INTEGER) "
            "!= interval_days "
            "OR result != CASE WHEN ABS(as_left_milli) > tolerance_milli "
            "THEN 'fail' WHEN ABS(as_found_milli) > tolerance_milli "
            "THEN 'adjusted' ELSE 'pass' END",
        )
        stale = format_ts(moment - timedelta(days=7))
        check(
            "warning",
            "mapping_study_running_stale",
            "mapping studies still running a week past their window",
            "SELECT COUNT(*) FROM mapping_studies WHERE status = 'running' AND window_end < ?",
            (stale,),
        )
        check(
            "warning",
            "calibration_overdue",
            "sensors with an active calibration plan due or never calibrated",
            CALIBRATION_DUE_SQL,
            (now,),
        )
        check(
            "warning",
            "calibration_failed_sensor_active",
            "active sensors whose latest calibration failed",
            "SELECT COUNT(*) FROM sensors s WHERE s.status = 'active' "
            "AND EXISTS (SELECT 1 FROM sensor_calibrations k "
            "WHERE k.sensor_id = s.id AND k.result = 'fail' "
            "AND k.id = (SELECT MAX(id) FROM sensor_calibrations "
            "WHERE sensor_id = s.id))",
        )

    if _table_exists(conn, "purchase_orders"):
        check(
            "error",
            "purchase_order_status_incoherent",
            "purchase orders whose status disagrees with stamps, lines, or receipt coverage",
            "SELECT COUNT(*) FROM purchase_orders po WHERE "
            "(po.status IN ('approved', 'partially_received', 'received') "
            "AND po.approved_at = '') "
            "OR (po.status = 'draft' AND po.approved_at != '') "
            "OR (po.status = 'cancelled') != (po.cancelled_at != '') "
            "OR (po.status != 'draft' AND NOT EXISTS "
            "(SELECT 1 FROM purchase_order_lines ln "
            "WHERE ln.purchase_order_id = po.id)) "
            "OR (po.status IN ('draft', 'cancelled') AND EXISTS "
            "(SELECT 1 FROM purchase_receipts r "
            "WHERE r.purchase_order_id = po.id)) "
            "OR (po.status = 'received' AND EXISTS "
            "(SELECT 1 FROM purchase_order_lines ln "
            "WHERE ln.purchase_order_id = po.id "
            "AND ln.qty_received < ln.qty_ordered)) "
            "OR (po.status = 'partially_received' AND ("
            "NOT EXISTS (SELECT 1 FROM purchase_order_lines ln "
            "WHERE ln.purchase_order_id = po.id "
            "AND ln.qty_received + ln.qty_rejected > 0) "
            "OR NOT EXISTS (SELECT 1 FROM purchase_order_lines ln "
            "WHERE ln.purchase_order_id = po.id "
            "AND ln.qty_received < ln.qty_ordered))) "
            "OR (po.status = 'approved' AND EXISTS "
            "(SELECT 1 FROM purchase_order_lines ln "
            "WHERE ln.purchase_order_id = po.id "
            "AND ln.qty_received + ln.qty_rejected > 0))",
        )
        check(
            "error",
            "purchase_receipt_totals_mismatch",
            "order lines whose receipt totals disagree with the receipt ledger",
            "SELECT COUNT(*) FROM purchase_order_lines ln WHERE "
            "ln.qty_received != (SELECT COALESCE(SUM(qty_received), 0) "
            "FROM purchase_receipt_lines "
            "WHERE purchase_order_line_id = ln.id) "
            "OR ln.qty_rejected != (SELECT COALESCE(SUM(qty_rejected), 0) "
            "FROM purchase_receipt_lines "
            "WHERE purchase_order_line_id = ln.id)",
        )
        check(
            "error",
            "supplier_invoice_incoherent",
            "supplier invoices mismatched to their order, mis-dated, "
            "lineless, overpaid, or void with payments",
            "SELECT COUNT(*) FROM supplier_invoices i "
            "JOIN purchase_orders po ON po.id = i.purchase_order_id WHERE "
            "i.supplier_id != po.supplier_id OR i.due_at < i.issued_at "
            "OR po.status = 'draft' "
            "OR NOT EXISTS (SELECT 1 FROM supplier_invoice_lines "
            "WHERE supplier_invoice_id = i.id) "
            "OR (SELECT COALESCE(SUM(amount_cents), 0) "
            "FROM supplier_payments WHERE supplier_invoice_id = i.id) > "
            "(SELECT COALESCE(SUM(qty * unit_cents), 0) "
            "FROM supplier_invoice_lines WHERE supplier_invoice_id = i.id) "
            "OR (i.voided_at != '' AND EXISTS "
            "(SELECT 1 FROM supplier_payments "
            "WHERE supplier_invoice_id = i.id))",
        )
        check(
            "warning",
            "supplier_invoice_overdue",
            "supplier invoices past due with money outstanding",
            SUPPLIER_INVOICE_OVERDUE_SQL,
            (today,),
        )
        check(
            "warning",
            "purchase_order_expected_overdue",
            "open purchase orders past their expected date",
            "SELECT COUNT(*) FROM purchase_orders "
            "WHERE status IN ('approved', 'partially_received') "
            "AND expected_at != '' AND expected_at < ?",
            (today,),
        )

    _crossdock_findings(conn, check, now=now, moment=moment)


# Cross-dock findings live in backup_doctor_ops4_crossdock;
# re-exported here so existing imports keep working.
from frostline.backup_doctor_ops4_crossdock import (  # noqa: E402
    CROSSDOCK_DWELL_BREACH_SQL as CROSSDOCK_DWELL_BREACH_SQL,  # noqa: PLC0414
)
from frostline.backup_doctor_ops4_crossdock import _crossdock_findings  # noqa: E402
