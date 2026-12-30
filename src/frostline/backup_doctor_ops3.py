"""Operations findings for ``doctor`` (count, portal, EDI, yard,
currency, shortfall).

Split out of :mod:`frostline.backup_doctor_ops` alongside the
commercial findings: every check is skipped when its tables are
absent, so older databases still get a report. Errors mean the
data itself is inconsistent (two active count policies, a
schedule item whose class disagrees with its velocity, EDI error
counts that disagree with the segment-error rows); warnings mean
operations need attention (overdue count items, staged EDI files
nobody applied).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import WINDOW_OVERLAP_SQL, _findings_context, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what stale means.
EDI_STALE_DAYS = 7
# Shared with the yard service default and observability_health.
YARD_STALE_CHECK_MINUTES = 240
# Rate cards priced in a non-base currency with no active FX rate
# to the base, as of two bound dates (today, today). Shared with
# observability_health so both verdicts count the same cards.
MISSING_FX_SQL = (
    "SELECT COUNT(*) FROM rate_card_currencies rc "
    "JOIN currencies c ON c.id = rc.currency_id "
    "JOIN currencies base ON base.is_base = 1 "
    "WHERE c.is_base = 0 AND NOT EXISTS ("
    "SELECT 1 FROM fx_rates f WHERE f.status = 'active' "
    "AND ((f.from_currency_id = c.id AND f.to_currency_id = base.id) "
    "OR (f.from_currency_id = base.id AND f.to_currency_id = c.id)) "
    "AND f.valid_from <= ? AND (f.valid_to = '' OR f.valid_to >= ?))"
)


def ops3_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Count, portal, EDI, yard, currency, and shortfall findings."""

    check, _now, today = _findings_context(conn, add, moment)
    if _table_exists(conn, "count_policies"):
        check(
            "error",
            "count_policy_multiple_active",
            "count policies active at the same time",
            "SELECT CASE WHEN COUNT(*) > 1 THEN COUNT(*) - 1 ELSE 0 END "
            "FROM count_policies WHERE status = 'active'",
        )
        check(
            "error",
            "count_schedule_open_under_retired",
            "open schedule items under retired or draft count policies",
            "SELECT COUNT(*) FROM count_schedule_items i "
            "JOIN count_policies p ON p.id = i.policy_id "
            "WHERE i.status IN ('scheduled', 'task_created') "
            "AND p.status != 'active'",
        )
        check(
            "error",
            "count_schedule_class_mismatch",
            "schedule items whose ABC class disagrees with their velocity",
            "SELECT COUNT(*) FROM count_schedule_items i "
            "JOIN count_policies p ON p.id = i.policy_id "
            "WHERE i.abc_class != CASE "
            "WHEN i.velocity_units >= p.a_min_velocity_units THEN 'A' "
            "WHEN i.velocity_units >= p.b_min_velocity_units THEN 'B' "
            "ELSE 'C' END",
        )
        check(
            "error",
            "count_schedule_count_mismatch",
            "completed schedule items whose count is missing, open, or at another location",
            "SELECT COUNT(*) FROM count_schedule_items i "
            "LEFT JOIN counts c ON c.id = i.count_id "
            "WHERE i.status = 'completed' AND (c.id IS NULL "
            "OR c.status != 'completed' OR c.location_id != i.location_id)",
        )
        if _table_exists(conn, "labour_tasks"):
            check(
                "error",
                "count_schedule_task_missing",
                "schedule items naming a labour task that does not exist",
                "SELECT COUNT(*) FROM count_schedule_items i "
                "WHERE i.labour_task_id IS NOT NULL AND NOT EXISTS "
                "(SELECT 1 FROM labour_tasks t WHERE t.id = i.labour_task_id)",
            )
        check(
            "warning",
            "count_schedule_overdue",
            "open schedule items past their due date",
            "SELECT COUNT(*) FROM count_schedule_items "
            "WHERE status IN ('scheduled', 'task_created') AND due_date < ?",
            (today,),
        )

    if _table_exists(conn, "portal_packs"):
        check(
            "error",
            "portal_pack_hash_duplicate",
            "statement packs duplicating a customer, period, and content hash",
            "SELECT COALESCE(SUM(n - 1), 0) FROM ("
            "SELECT COUNT(*) AS n FROM portal_packs "
            "GROUP BY customer_id, period_start, period_end, "
            "content_sha256 HAVING COUNT(*) > 1)",
        )
        check(
            "warning",
            "portal_pack_directory_blank",
            "statement packs with no recorded directory",
            "SELECT COUNT(*) FROM portal_packs WHERE directory = ''",
        )

    if _table_exists(conn, "edi_interchanges"):
        check(
            "error",
            "edi_error_count_mismatch",
            "EDI interchanges or staged orders whose error count "
            "disagrees with their segment errors",
            "SELECT (SELECT COUNT(*) FROM edi_interchanges i "
            "WHERE i.error_count != (SELECT COUNT(*) FROM edi_segment_errors e "
            "WHERE e.interchange_id = i.id)) "
            "+ (SELECT COUNT(*) FROM edi_staged_orders s "
            "WHERE s.error_count != (SELECT COUNT(*) FROM edi_segment_errors e "
            "WHERE e.staged_order_id = s.id))",
        )
        check(
            "error",
            "edi_status_incoherent",
            "EDI interchanges whose status disagrees with their staged orders",
            "SELECT COUNT(*) FROM edi_interchanges i WHERE "
            "(i.status = 'applied' AND EXISTS ("
            "SELECT 1 FROM edi_staged_orders s "
            "WHERE s.interchange_id = i.id AND s.status != 'applied')) "
            "OR (i.status = 'rejected' AND EXISTS ("
            "SELECT 1 FROM edi_staged_orders s "
            "WHERE s.interchange_id = i.id AND s.status = 'applied')) "
            "OR (i.status = 'partial' AND (NOT EXISTS ("
            "SELECT 1 FROM edi_staged_orders s "
            "WHERE s.interchange_id = i.id AND s.status = 'applied') "
            "OR NOT EXISTS (SELECT 1 FROM edi_staged_orders s "
            "WHERE s.interchange_id = i.id AND s.status != 'applied'))) "
            "OR (i.status = 'staged' AND EXISTS ("
            "SELECT 1 FROM edi_staged_orders s "
            "WHERE s.interchange_id = i.id AND s.status = 'applied'))",
        )
        check(
            "error",
            "edi_transaction_count_mismatch",
            "EDI interchanges whose transaction count disagrees with their staged orders",
            "SELECT COUNT(*) FROM edi_interchanges i "
            "WHERE i.transaction_count != ("
            "SELECT COUNT(*) FROM edi_staged_orders s "
            "WHERE s.interchange_id = i.id)",
        )
        stale = format_ts(moment - timedelta(days=EDI_STALE_DAYS))
        check(
            "warning",
            "edi_staged_stale",
            "EDI interchanges staged or partial for over a week",
            "SELECT COUNT(*) FROM edi_interchanges "
            "WHERE status IN ('staged', 'partial') AND received_at < ?",
            (stale,),
        )
        check(
            "warning",
            "edi_error_orders",
            "staged EDI orders blocked by errors",
            "SELECT COUNT(*) FROM edi_staged_orders WHERE status = 'error'",
        )

    if _table_exists(conn, "yard_stays"):
        check(
            "error",
            "yard_parked_incoherent",
            "parked yard stays on retired vehicles or non-active spots, "
            "or spots that do not accept the vehicle kind",
            "SELECT COUNT(*) FROM yard_stays s "
            "JOIN yard_vehicles v ON v.id = s.vehicle_id "
            "JOIN yard_spots sp ON sp.id = s.spot_id "
            "WHERE s.status = 'parked' AND (v.status = 'retired' "
            "OR sp.status != 'active' "
            "OR (v.kind = 'reefer_trailer' AND sp.kind NOT IN "
            "('trailer', 'reefer_plug')) "
            "OR (v.kind = 'trailer' AND sp.kind != 'trailer') "
            "OR (v.kind = 'reefer_container' AND sp.kind NOT IN "
            "('container', 'reefer_plug')) "
            "OR (v.kind = 'container' AND sp.kind != 'container'))",
        )
        check(
            "error",
            "yard_parked_duplicate",
            "vehicles or spots holding more than one parked stay",
            "SELECT (SELECT COALESCE(SUM(n - 1), 0) FROM ("
            "SELECT COUNT(*) AS n FROM yard_stays WHERE status = 'parked' "
            "GROUP BY vehicle_id HAVING COUNT(*) > 1)) "
            "+ (SELECT COALESCE(SUM(n - 1), 0) FROM ("
            "SELECT COUNT(*) AS n FROM yard_stays WHERE status = 'parked' "
            "GROUP BY spot_id HAVING COUNT(*) > 1))",
        )
        check(
            "error",
            "yard_stay_ledger_incoherent",
            "yard stays whose move ledger lacks its check-in or "
            "check-out, or checks a parked stay out",
            "SELECT COUNT(*) FROM yard_stays s WHERE "
            "NOT EXISTS (SELECT 1 FROM yard_moves m "
            "WHERE m.stay_id = s.id AND m.kind = 'check_in') "
            "OR (s.status = 'departed' AND NOT EXISTS ("
            "SELECT 1 FROM yard_moves m WHERE m.stay_id = s.id "
            "AND m.kind = 'check_out')) "
            "OR (s.status = 'parked' AND EXISTS ("
            "SELECT 1 FROM yard_moves m WHERE m.stay_id = s.id "
            "AND m.kind = 'check_out'))",
        )
        check(
            "error",
            "yard_temp_check_incoherent",
            "yard temperature checks whose deviation or excursion "
            "flag disagrees, on dry vehicles, or before check-in",
            "SELECT COUNT(*) FROM yard_temp_checks c "
            "JOIN yard_vehicles v ON v.id = c.vehicle_id "
            "JOIN yard_stays s ON s.id = c.stay_id "
            "WHERE c.deviation_milli != c.temp_milli - c.setpoint_milli "
            "OR c.excursion != (ABS(c.deviation_milli) > c.tolerance_milli) "
            "OR v.kind NOT IN ('reefer_trailer', 'reefer_container') "
            "OR c.checked_at < s.checked_in_at",
        )
        check(
            "warning",
            "yard_reefer_unplugged",
            "parked reefer vehicles not on a reefer plug spot",
            "SELECT COUNT(*) FROM yard_stays s "
            "JOIN yard_vehicles v ON v.id = s.vehicle_id "
            "JOIN yard_spots sp ON sp.id = s.spot_id "
            "WHERE s.status = 'parked' "
            "AND v.kind IN ('reefer_trailer', 'reefer_container') "
            "AND sp.kind != 'reefer_plug'",
        )
        stale_check = format_ts(moment - timedelta(minutes=YARD_STALE_CHECK_MINUTES))
        check(
            "warning",
            "yard_temp_check_stale",
            "parked reefer vehicles without a recent temperature check",
            "SELECT COUNT(*) FROM yard_stays s "
            "JOIN yard_vehicles v ON v.id = s.vehicle_id "
            "WHERE s.status = 'parked' "
            "AND v.kind IN ('reefer_trailer', 'reefer_container') "
            "AND s.checked_in_at < ? "
            "AND NOT EXISTS (SELECT 1 FROM yard_temp_checks c "
            "WHERE c.stay_id = s.id AND c.checked_at >= ?)",
            (stale_check, stale_check),
        )
        recent = format_ts(moment - timedelta(days=7))
        check(
            "warning",
            "yard_excursion_recent",
            "yard temperature excursions in the last seven days",
            "SELECT COUNT(*) FROM yard_temp_checks WHERE excursion = 1 AND checked_at >= ?",
            (recent,),
        )
        dwell = format_ts(moment - timedelta(days=7))
        check(
            "warning",
            "yard_dwell_long",
            "vehicles parked in the yard for over seven days",
            "SELECT COUNT(*) FROM yard_stays WHERE status = 'parked' AND checked_in_at < ?",
            (dwell,),
        )

    if _table_exists(conn, "currencies"):
        check(
            "error",
            "currency_base_incoherent",
            "base currencies beyond the first, or a retired base currency",
            "SELECT (SELECT CASE WHEN COUNT(*) > 1 THEN COUNT(*) - 1 ELSE 0 END "
            "FROM currencies WHERE is_base = 1) "
            "+ (SELECT COUNT(*) FROM currencies "
            "WHERE is_base = 1 AND status = 'retired')",
        )
        check(
            "error",
            "fx_rate_overlap",
            "active FX rates whose windows overlap for one pair",
            "SELECT COUNT(*) FROM fx_rates a JOIN fx_rates b "  # noqa: S608 - fixed fragment
            "ON a.from_currency_id = b.from_currency_id "
            "AND a.to_currency_id = b.to_currency_id AND a.id < b.id "
            "WHERE a.status = 'active' AND b.status = 'active' "
            f"AND {WINDOW_OVERLAP_SQL}",
        )
        check(
            "error",
            "invoice_currency_incoherent",
            "invoice currency snapshots partial, mis-totalled, or on drafts",
            "SELECT COUNT(*) FROM invoice_currencies ic "
            "JOIN invoices i ON i.id = ic.invoice_id WHERE "
            "(ic.snapshotted_at = '' AND (ic.fx_rate_numerator IS NOT NULL "
            "OR ic.total_base_cents IS NOT NULL)) "
            "OR (ic.snapshotted_at != '' AND (ic.fx_rate_numerator IS NULL "
            "OR ic.fx_rate_denominator IS NULL "
            "OR ic.subtotal_base_cents IS NULL OR ic.tax_base_cents IS NULL "
            "OR ic.total_base_cents IS NULL "
            "OR ic.total_base_cents != ic.subtotal_base_cents + ic.tax_base_cents "
            "OR i.status = 'draft'))",
        )
        check(
            "error",
            "rate_card_currency_retired",
            "active rate cards assigned a retired currency",
            "SELECT COUNT(*) FROM rate_card_currencies rc "
            "JOIN rate_cards card ON card.id = rc.rate_card_id "
            "JOIN currencies c ON c.id = rc.currency_id "
            "WHERE card.active = 1 AND c.status = 'retired'",
        )
        check(
            "warning",
            "currency_no_base",
            "currencies recorded with no base currency chosen",
            "SELECT CASE WHEN EXISTS (SELECT 1 FROM currencies) "
            "AND NOT EXISTS (SELECT 1 FROM currencies WHERE is_base = 1) "
            "THEN 1 ELSE 0 END",
        )
        soon = (moment + timedelta(days=30)).date().isoformat()
        check(
            "warning",
            "fx_rate_expiring",
            "active FX rates expiring within thirty days",
            "SELECT COUNT(*) FROM fx_rates WHERE status = 'active' "
            "AND valid_to != '' AND valid_to >= ? AND valid_to <= ?",
            (today, soon),
        )
        check(
            "warning",
            "rate_card_currency_no_fx",
            "rate cards priced in a non-base currency with no active FX rate to the base",
            MISSING_FX_SQL,
            (today, today),
        )

    if _table_exists(conn, "contract_shortfall_billing"):
        check(
            "error",
            "shortfall_link_incoherent",
            "shortfall billing links whose charge arithmetic, month, "
            "invoice customer, or invoice line disagrees",
            "SELECT COUNT(*) FROM contract_shortfall_billing b "
            "JOIN customer_contracts c ON c.id = b.contract_id "
            "JOIN invoices i ON i.id = b.invoice_id WHERE "
            "b.charge_cents != (b.shortfall_unit_days * b.storage_rate_cents "
            "* b.fee_bps + 5000) / 10000 "
            "OR b.month || '-01' > c.valid_to "
            "OR date(b.month || '-01', '+1 month', '-1 day') < c.valid_from "
            "OR i.customer_id != c.customer_id "
            "OR NOT EXISTS (SELECT 1 FROM invoice_lines l "
            "WHERE l.invoice_id = i.id AND l.kind = 'shortfall' "
            "AND l.amount_cents = b.charge_cents)",
        )
        check(
            "error",
            "shortfall_link_duplicate_active",
            "contract-months holding more than one active shortfall link",
            "SELECT COALESCE(SUM(n - 1), 0) FROM ("
            "SELECT COUNT(*) AS n FROM contract_shortfall_billing "
            "WHERE released_at = '' GROUP BY contract_id, month "
            "HAVING COUNT(*) > 1)",
        )
        check(
            "warning",
            "shortfall_link_void_invoice",
            "active shortfall links still claimed by void invoices",
            "SELECT COUNT(*) FROM contract_shortfall_billing b "
            "JOIN invoices i ON i.id = b.invoice_id "
            "WHERE b.released_at = '' AND i.status = 'void'",
        )
        check(
            "warning",
            "shortfall_link_billed_early",
            "shortfall links billed before their month settled",
            "SELECT COUNT(*) FROM contract_shortfall_billing b "
            "JOIN customer_contracts c ON c.id = b.contract_id "
            "WHERE substr(b.billed_at, 1, 10) <= MIN("
            "date(b.month || '-01', '+1 month', '-1 day'), c.valid_to)",
        )
