"""Operations checks for the health verdict (count, portal, EDI,
yard, currency, shortfall).

Split out of :mod:`frostline.observability_health` alongside the
commercial checks: each check is skipped when its tables are
absent, and the stale threshold is shared with ``doctor`` so the
two verdicts can never disagree about what stale means.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_ops3 import EDI_STALE_DAYS, MISSING_FX_SQL, YARD_STALE_CHECK_MINUTES
from frostline.timeutil import format_ts


def _check(name: str, status: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, **extra}


def ops3_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Count, portal, EDI, yard, currency, and shortfall red flags."""
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "count_policies"):
        active = _count(conn, "SELECT COUNT(*) FROM count_policies WHERE status = 'active'")
        overdue = _count(
            conn,
            "SELECT COUNT(*) FROM count_schedule_items "
            "WHERE status IN ('scheduled', 'task_created') AND due_date < ?",
            (today,),
        )
        checks.append(
            _check(
                "count_policies_alerts",
                "degraded" if active > 1 or overdue else "ok",
                f"{active} active count polic"
                f"{'y' if active == 1 else 'ies'}, "
                f"{overdue} open schedule item(s) overdue",
                active_policies=active,
                overdue_items=overdue,
            )
        )
    if _table_exists(conn, "portal_packs"):
        # Last complete calendar month is the pack every non-closed
        # customer should already hold.
        first_of_month = moment.replace(day=1)
        period_end = (first_of_month - timedelta(days=1)).date().isoformat()
        period_start = period_end[:8] + "01"
        missing = _count(
            conn,
            "SELECT COUNT(*) FROM customers c WHERE c.status != 'closed' "
            "AND NOT EXISTS (SELECT 1 FROM portal_packs pk "
            "WHERE pk.customer_id = c.id AND pk.period_start = ? "
            "AND pk.period_end = ?)",
            (period_start, period_end),
        )
        checks.append(
            _check(
                "portal_alerts",
                "degraded" if missing else "ok",
                f"{missing} customer(s) without a statement pack "
                f"for {period_start} to {period_end}",
                missing_packs=missing,
                period_start=period_start,
                period_end=period_end,
            )
        )
    if _table_exists(conn, "edi_interchanges"):
        stale = format_ts(moment - timedelta(days=EDI_STALE_DAYS))
        unapplied = _count(
            conn,
            "SELECT COUNT(*) FROM edi_interchanges "
            "WHERE status IN ('staged', 'partial') AND received_at < ?",
            (stale,),
        )
        error_orders = _count(conn, "SELECT COUNT(*) FROM edi_staged_orders WHERE status = 'error'")
        checks.append(
            _check(
                "edi_alerts",
                "degraded" if unapplied or error_orders else "ok",
                f"{unapplied} EDI interchange(s) unapplied for over "
                f"{EDI_STALE_DAYS} days, {error_orders} staged order(s) in error",
                stale_interchanges=unapplied,
                error_orders=error_orders,
            )
        )
    if _table_exists(conn, "yard_stays"):
        unplugged = _count(
            conn,
            "SELECT COUNT(*) FROM yard_stays s "
            "JOIN yard_vehicles v ON v.id = s.vehicle_id "
            "JOIN yard_spots sp ON sp.id = s.spot_id "
            "WHERE s.status = 'parked' "
            "AND v.kind IN ('reefer_trailer', 'reefer_container') "
            "AND sp.kind != 'reefer_plug'",
        )
        stale_at = format_ts(moment - timedelta(minutes=YARD_STALE_CHECK_MINUTES))
        stale_checks = _count(
            conn,
            "SELECT COUNT(*) FROM yard_stays s "
            "JOIN yard_vehicles v ON v.id = s.vehicle_id "
            "WHERE s.status = 'parked' "
            "AND v.kind IN ('reefer_trailer', 'reefer_container') "
            "AND s.checked_in_at < ? "
            "AND NOT EXISTS (SELECT 1 FROM yard_temp_checks c "
            "WHERE c.stay_id = s.id AND c.checked_at >= ?)",
            (stale_at, stale_at),
        )
        excursions = _count(
            conn,
            "SELECT COUNT(*) FROM yard_temp_checks WHERE excursion = 1 AND checked_at >= ?",
            (format_ts(moment - timedelta(days=7)),),
        )
        checks.append(
            _check(
                "yard_alerts",
                "degraded" if unplugged or stale_checks or excursions else "ok",
                f"{unplugged} parked reefer(s) unplugged, {stale_checks} without a "
                f"recent temperature check, {excursions} excursion(s) "
                "in the last seven days",
                unplugged_reefers=unplugged,
                stale_temp_checks=stale_checks,
                recent_excursions=excursions,
            )
        )
    if _table_exists(conn, "currencies"):
        recorded = _count(conn, "SELECT COUNT(*) FROM currencies")
        bases = _count(conn, "SELECT COUNT(*) FROM currencies WHERE is_base = 1")
        missing_fx = _count(conn, MISSING_FX_SQL, (today, today))
        checks.append(
            _check(
                "currency_alerts",
                "degraded" if (recorded and not bases) or missing_fx else "ok",
                f"{recorded} currenc{'y' if recorded == 1 else 'ies'} recorded, "
                f"{bases} base, {missing_fx} rate card(s) priced in a "
                "non-base currency without an active FX rate",
                currencies=recorded,
                base_currencies=bases,
                missing_fx_assignments=missing_fx,
            )
        )
    if _table_exists(conn, "contract_shortfall_billing"):
        void_claimed = _count(
            conn,
            "SELECT COUNT(*) FROM contract_shortfall_billing b "
            "JOIN invoices i ON i.id = b.invoice_id "
            "WHERE b.released_at = '' AND i.status = 'void'",
        )
        checks.append(
            _check(
                "shortfall_alerts",
                "degraded" if void_claimed else "ok",
                f"{void_claimed} active shortfall link(s) still claimed by void invoices",
                void_invoice_links=void_claimed,
            )
        )
    return checks
