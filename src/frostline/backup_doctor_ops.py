"""Operations findings for ``doctor``: returns through dock.

Split out of :mod:`frostline.backup_doctor` alongside
:mod:`frostline.backup_doctor_domains`, with claims, waves, and
recall findings in :mod:`frostline.backup_doctor_ops2`: every check
is skipped when
its tables are absent, so older databases still get a report.
Errors mean the ledger or lifecycle data itself is inconsistent
(negative pallet stock, a completed job that missed its target,
overlapping shifts or dock bookings, a billing link that disagrees
with its job or invoice line); warnings mean operations need
attention (stale open returns, overdue tempering jobs, booked
trucks past their no-show grace, unbilled tempering charges).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_commercial import commercial_findings
from frostline.backup_doctor_domains import _findings_context, _table_exists
from frostline.backup_doctor_holds import (
    ops26_findings,
    ops27_findings,
    ops28_findings,
    ops29_findings,
    ops30_findings,
    ops31_findings,
    ops32_findings,
    ops33_findings,
    ops34_findings,
    ops35_findings,
    ops36_findings,
    ops37_findings,
    ops38_findings,
)
from frostline.backup_doctor_ops2 import ops2_findings
from frostline.backup_doctor_ops3 import ops3_findings
from frostline.backup_doctor_ops4 import ops4_findings
from frostline.backup_doctor_ops5 import ops5_findings
from frostline.backup_doctor_ops6 import ops6_findings
from frostline.backup_doctor_ops7 import ops7_findings
from frostline.backup_doctor_ops8 import ops8_findings
from frostline.backup_doctor_ops9 import ops9_findings
from frostline.backup_doctor_ops10 import ops10_findings
from frostline.backup_doctor_ops11 import ops11_findings
from frostline.backup_doctor_ops12 import ops12_findings
from frostline.backup_doctor_ops13 import ops13_findings
from frostline.backup_doctor_ops14 import ops14_findings
from frostline.backup_doctor_ops15 import ops15_findings
from frostline.backup_doctor_ops16 import ops16_findings
from frostline.backup_doctor_ops17 import ops17_findings
from frostline.backup_doctor_ops18 import ops18_findings
from frostline.backup_doctor_ops19 import ops19_findings
from frostline.backup_doctor_ops20 import ops20_findings
from frostline.backup_doctor_ops21 import ops21_findings
from frostline.backup_doctor_ops22 import ops22_findings
from frostline.backup_doctor_ops23 import ops23_findings
from frostline.backup_doctor_ops24 import ops24_findings
from frostline.backup_doctor_ops25 import ops25_findings
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health verdict
# can never disagree about what negative pallet stock means.
PALLET_NEGATIVE_STOCK_SQL = (
    "SELECT COUNT(*) FROM pallet_types pt WHERE "
    "(SELECT COALESCE(SUM(CASE m.kind "
    "WHEN 'received_in' THEN m.qty "
    "WHEN 'returned' THEN m.qty "
    "WHEN 'repaired' THEN m.qty "
    "WHEN 'shipped_out' THEN -m.qty "
    "WHEN 'damaged' THEN CASE WHEN m.customer_id IS NULL "
    "THEN -m.qty ELSE 0 END "
    "WHEN 'lost' THEN CASE WHEN m.customer_id IS NULL "
    "THEN -m.qty ELSE 0 END ELSE 0 END), 0) "
    "FROM pallet_movements m WHERE m.pallet_type_id = pt.id) < 0"
)

# Shared with observability_health so doctor and the health verdict
# can never disagree about tempering-billing alerts.
TEMPERING_BILLING_VOID_LINK_SQL = (
    "SELECT COUNT(*) FROM tempering_job_billing b "
    "JOIN invoices i ON i.id = b.invoice_id "
    "WHERE b.released_at = '' AND i.status = 'void'"
)
TEMPERING_JOB_UNBILLED_STALE_SQL = (
    "SELECT COUNT(*) FROM tempering_jobs j "
    "WHERE j.status = 'completed' AND j.charge_cents > 0 "
    "AND j.finished_at < ? AND NOT EXISTS "
    "(SELECT 1 FROM tempering_job_billing b "
    "JOIN invoices i ON i.id = b.invoice_id "
    "WHERE b.job_id = j.id AND b.released_at = '' "
    "AND i.status != 'void')"
)


def ops_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Returns, pallets, and tempering findings."""

    check, now, _today = _findings_context(conn, add, moment)
    if _table_exists(conn, "return_authorizations"):
        cutoff_30d = format_ts(moment - timedelta(days=30))
        check(
            "error",
            "return_line_over_dispositioned",
            "return lines dispositioning or receiving more than expected",
            "SELECT COUNT(*) FROM return_lines "
            "WHERE received_qty > expected_qty "
            "OR restocked_qty + quarantined_qty + disposed_qty > received_qty",
        )
        check(
            "error",
            "closed_return_awaiting_inspection",
            "closed returns still carrying undispositioned received units",
            "SELECT COUNT(DISTINCT r.id) FROM return_authorizations r "
            "JOIN return_lines ln ON ln.return_id = r.id "
            "WHERE r.status = 'closed' AND ln.restocked_qty + "
            "ln.quarantined_qty + ln.disposed_qty < ln.received_qty",
        )
        check(
            "warning",
            "return_open_stale",
            "returns authorized or received more than 30 days ago and still open",
            "SELECT COUNT(*) FROM return_authorizations "
            "WHERE status IN ('authorized', 'received') AND authorized_at < ?",
            (cutoff_30d,),
        )
        check(
            "warning",
            "open_return_for_closed_customer",
            "open returns belonging to closed customers",
            "SELECT COUNT(*) FROM return_authorizations r "
            "JOIN customers c ON c.id = r.customer_id "
            "WHERE c.status = 'closed' "
            "AND r.status IN ('authorized', 'received', 'inspected')",
        )

    if _table_exists(conn, "pallet_types"):
        check(
            "error",
            "pallet_stock_negative",
            "pallet types whose movement ledger ends with negative stock",
            PALLET_NEGATIVE_STOCK_SQL,
        )
        check(
            "error",
            "pallet_repair_pool_negative",
            "pallet types repaired beyond their damaged pool",
            "SELECT COUNT(*) FROM pallet_types pt WHERE "
            "(SELECT COALESCE(SUM(CASE "
            "WHEN m.kind = 'damaged' AND m.customer_id IS NULL THEN m.qty "
            "WHEN m.kind = 'repaired' THEN -m.qty ELSE 0 END), 0) "
            "FROM pallet_movements m WHERE m.pallet_type_id = pt.id) < 0",
        )
        check(
            "warning",
            "pallet_movement_after_retired",
            "pallet movements dated after their type was retired",
            "SELECT COUNT(*) FROM pallet_movements m "
            "JOIN pallet_types pt ON pt.id = m.pallet_type_id "
            "WHERE pt.status = 'retired' AND pt.retired_at != '' "
            "AND m.occurred_at > pt.retired_at",
        )

    if _table_exists(conn, "tempering_jobs"):
        check(
            "error",
            "tempering_completed_target_missed",
            "completed tempering jobs whose achieved core missed target",
            "SELECT COUNT(*) FROM tempering_jobs WHERE status = 'completed' "
            "AND achieved_core_milli IS NOT NULL AND ("
            "(kind = 'blast_freeze' AND achieved_core_milli > target_core_milli) "
            "OR (kind = 'temper' AND ABS(achieved_core_milli - "
            "target_core_milli) > tolerance_milli))",
        )
        check(
            "error",
            "tempering_failed_without_hold",
            "failed tempering job lines not flagged on quality hold",
            "SELECT COUNT(*) FROM tempering_job_lines ln "
            "JOIN tempering_jobs j ON j.id = ln.job_id "
            "WHERE j.status = 'failed' AND ln.quality_hold = 0",
        )
        check(
            "warning",
            "tempering_job_overdue",
            "tempering jobs running past their scheduled end, or scheduled and never started",
            "SELECT COUNT(*) FROM tempering_jobs "
            "WHERE (status = 'running' AND scheduled_end_at < ?) "
            "OR (status = 'scheduled' AND scheduled_start_at < ?)",
            (now, format_ts(moment - timedelta(days=1))),
        )
        check(
            "warning",
            "tempering_open_job_dead_chamber",
            "open tempering jobs in a chamber that is not active",
            "SELECT COUNT(*) FROM tempering_jobs j "
            "JOIN chambers ch ON ch.id = j.chamber_id "
            "WHERE j.status IN ('scheduled', 'running') "
            "AND ch.status != 'active'",
        )

    if _table_exists(conn, "labour_workers"):
        check(
            "error",
            "labour_shift_overlap",
            "workers with overlapping shifts",
            "SELECT COUNT(*) FROM labour_shifts a "
            "JOIN labour_shifts b ON b.worker_id = a.worker_id "
            "AND b.id > a.id AND b.starts_at < a.ends_at "
            "AND b.ends_at > a.starts_at",
        )
        check(
            "error",
            "labour_multiple_in_progress",
            "workers with more than one task in progress",
            "SELECT COUNT(*) FROM (SELECT worker_id FROM labour_tasks "
            "WHERE status = 'in_progress' AND worker_id IS NOT NULL "
            "GROUP BY worker_id HAVING COUNT(*) > 1)",
        )
        check(
            "error",
            "labour_task_window_overlap",
            "workers with overlapping assigned task windows",
            "SELECT COUNT(*) FROM labour_tasks a "
            "JOIN labour_tasks b ON b.worker_id = a.worker_id "
            "AND b.id > a.id "
            "AND a.status IN ('assigned', 'in_progress') "
            "AND b.status IN ('assigned', 'in_progress') "
            "AND a.window_start != '' AND b.window_start != '' "
            "AND b.window_start < a.window_end "
            "AND b.window_end > a.window_start",
        )
        check(
            "warning",
            "labour_live_task_inactive_worker",
            "assigned or in-progress tasks held by suspended or departed workers",
            "SELECT COUNT(*) FROM labour_tasks t "
            "JOIN labour_workers w ON w.id = t.worker_id "
            "WHERE t.status IN ('assigned', 'in_progress') "
            "AND w.status != 'active'",
        )
        check(
            "warning",
            "labour_task_open_stale",
            "tasks open and unassigned for more than 7 days",
            "SELECT COUNT(*) FROM labour_tasks WHERE status = 'open' AND created_at < ?",
            (format_ts(moment - timedelta(days=7)),),
        )
        check(
            "warning",
            "labour_task_window_passed",
            "assigned tasks whose window has ended without starting",
            "SELECT COUNT(*) FROM labour_tasks "
            "WHERE status = 'assigned' AND window_end != '' "
            "AND window_end < ?",
            (now,),
        )

    if _table_exists(conn, "dock_doors"):
        check(
            "error",
            "dock_appointment_overlap",
            "holding dock appointments overlapping on one door",
            "SELECT COUNT(*) FROM dock_appointments a "
            "JOIN dock_appointments b ON b.door_id = a.door_id "
            "AND b.id > a.id "
            "AND a.status IN ('booked', 'checked_in', 'loading') "
            "AND b.status IN ('booked', 'checked_in', 'loading') "
            "AND b.window_start < a.window_end "
            "AND b.window_end > a.window_start",
        )
        check(
            "error",
            "dock_holding_on_retired_door",
            "holding appointments on retired doors or with closed carriers",
            "SELECT COUNT(*) FROM dock_appointments a "
            "JOIN dock_doors d ON d.id = a.door_id "
            "JOIN dock_carriers c ON c.id = a.carrier_id "
            "WHERE a.status IN ('booked', 'checked_in', 'loading') "
            "AND (d.status = 'retired' OR c.status = 'closed')",
        )
        check(
            "error",
            "dock_truck_on_maintenance_door",
            "checked-in or loading trucks on doors not active",
            "SELECT COUNT(*) FROM dock_appointments a "
            "JOIN dock_doors d ON d.id = a.door_id "
            "WHERE a.status IN ('checked_in', 'loading') "
            "AND d.status != 'active'",
        )
        check(
            "warning",
            "dock_no_show_overdue",
            "booked appointments past window end plus no-show grace",
            "SELECT COUNT(*) FROM dock_appointments WHERE status = 'booked' AND window_end < ?",
            (format_ts(moment - timedelta(minutes=30)),),
        )
        check(
            "warning",
            "dock_truck_long_dwell",
            "trucks checked in more than 24 hours without departing",
            "SELECT COUNT(*) FROM dock_appointments "
            "WHERE status IN ('checked_in', 'loading') "
            "AND arrived_at != '' AND arrived_at < ?",
            (format_ts(moment - timedelta(hours=24)),),
        )

    if _table_exists(conn, "tempering_job_billing"):
        check(
            "error",
            "tempering_billing_link_mismatch",
            "billing links whose job is not completed at the linked charge",
            "SELECT COUNT(*) FROM tempering_job_billing b "
            "JOIN tempering_jobs j ON j.id = b.job_id "
            "WHERE j.status != 'completed' "
            "OR COALESCE(j.charge_cents, 0) != b.charge_cents",
        )
        check(
            "error",
            "tempering_billing_line_missing",
            "billing links without a matching tempering invoice line",
            "SELECT COUNT(*) FROM tempering_job_billing b "
            "WHERE NOT EXISTS (SELECT 1 FROM invoice_lines ln "
            "WHERE ln.invoice_id = b.invoice_id "
            "AND ln.kind = 'tempering' "
            "AND ln.amount_cents = b.charge_cents)",
        )
        check(
            "error",
            "tempering_billing_customer_mismatch",
            "billing links joining a job and invoice of different customers",
            "SELECT COUNT(*) FROM tempering_job_billing b "
            "JOIN tempering_jobs j ON j.id = b.job_id "
            "JOIN invoices i ON i.id = b.invoice_id "
            "WHERE i.customer_id != j.customer_id",
        )
        check(
            "warning",
            "tempering_billing_void_link_active",
            "active billing links on void invoices awaiting release or rebilling",
            TEMPERING_BILLING_VOID_LINK_SQL,
        )
        check(
            "warning",
            "tempering_job_unbilled_stale",
            "completed tempering jobs with a charge unbilled for over 30 days",
            TEMPERING_JOB_UNBILLED_STALE_SQL,
            (format_ts(moment - timedelta(days=30)),),
        )
    for findings in (
        ops2_findings,
        commercial_findings,
        ops3_findings,
        ops4_findings,
        ops5_findings,
        ops6_findings,
        ops7_findings,
        ops8_findings,
        ops9_findings,
        ops10_findings,
        ops11_findings,
        ops12_findings,
        ops13_findings,
        ops14_findings,
        ops15_findings,
        ops16_findings,
        ops17_findings,
        ops18_findings,
        ops19_findings,
        ops20_findings,
        ops21_findings,
        ops22_findings,
        ops23_findings,
        ops24_findings,
        ops25_findings,
        ops26_findings,
        ops27_findings,
        ops28_findings,
        ops29_findings,
        ops30_findings,
        ops31_findings,
        ops32_findings,
        ops33_findings,
        ops34_findings,
        ops35_findings,
        ops36_findings,
        ops37_findings,
        ops38_findings,
    ):
        findings(conn, add, moment=moment)
