"""Contract, detention, and tax checks for the health verdict.

Split out of :mod:`frostline.observability_health` alongside the
claims/waves/recall checks: each check is skipped when its tables
are absent, and the stale thresholds are shared with ``doctor``
so the two verdicts can never disagree about what stale means.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_commercial import (
    CONTRACT_EXPIRY_DAYS,
    DETENTION_STALE_DAYS,
)
from frostline.backup_doctor_domains import _count, _table_exists
from frostline.timeutil import format_ts


def _check(name: str, status: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, **extra}


def commercial_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Contract, detention billing, and tax red flags."""
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "customer_contracts"):
        past_window = _count(
            conn,
            "SELECT COUNT(*) FROM customer_contracts WHERE status = 'active' AND valid_to < ?",
            (today,),
        )
        expiring = _count(
            conn,
            "SELECT COUNT(*) FROM customer_contracts "
            "WHERE status = 'active' AND valid_to >= ? AND valid_to <= ?",
            (today, format_ts(moment + timedelta(days=CONTRACT_EXPIRY_DAYS))[:10]),
        )
        checks.append(
            _check(
                "contracts_alerts",
                "degraded" if past_window or expiring else "ok",
                f"{past_window} active contract(s) past their window, "
                f"{expiring} ending within {CONTRACT_EXPIRY_DAYS} days",
                active_past_window=past_window,
                expiring_soon=expiring,
            )
        )
    if _table_exists(conn, "dock_detention_billing"):
        stale = format_ts(moment - timedelta(days=DETENTION_STALE_DAYS))
        owed = (
            "a.status = 'completed' AND a.departed_at != '' "
            "AND a.departed_at > a.window_end "
            "AND a.detention_rate_cents_per_minute > 0 "
            "AND a.departed_at < ? "
            "AND NOT EXISTS (SELECT 1 FROM dock_detention_billing b "
            "JOIN invoices i ON i.id = b.invoice_id "
            "WHERE b.appointment_id = a.id AND b.released_at = '' "
            "AND i.status != 'void')"
        )
        joins = (
            "LEFT JOIN dock_detention_assignments assign "
            "ON assign.appointment_id = a.id "
            "LEFT JOIN receipts ON a.reference_kind = 'receipt' "
            "AND receipts.reference = a.reference_code "
            "LEFT JOIN orders ON a.reference_kind = 'order' "
            "AND orders.reference = a.reference_code"
        )
        payer = "COALESCE(assign.customer_id, receipts.customer_id, orders.customer_id)"
        unassigned = _count(
            conn,
            f"SELECT COUNT(*) FROM dock_appointments a {joins} "  # noqa: S608
            f"WHERE {owed} AND {payer} IS NULL",
            (stale,),
        )
        unbilled = _count(
            conn,
            f"SELECT COUNT(*) FROM dock_appointments a {joins} "  # noqa: S608
            f"WHERE {owed} AND {payer} IS NOT NULL",
            (stale,),
        )
        checks.append(
            _check(
                "detention_alerts",
                "degraded" if unassigned or unbilled else "ok",
                f"{unassigned} detention charge(s) unassigned and "
                f"{unbilled} unbilled for over {DETENTION_STALE_DAYS} days",
                unassigned_stale=unassigned,
                unbilled_stale=unbilled,
            )
        )
    if _table_exists(conn, "tax_jurisdictions"):
        expired = _count(
            conn,
            "SELECT COUNT(*) FROM customer_tax_profiles "
            "WHERE exempt = 1 AND exemption_expires_on < ?",
            (today,),
        )
        retired = _count(
            conn,
            "SELECT COUNT(*) FROM customer_tax_profiles p "
            "JOIN tax_jurisdictions j ON j.id = p.jurisdiction_id "
            "WHERE j.status = 'retired'",
        )
        checks.append(
            _check(
                "tax_alerts",
                "degraded" if expired or retired else "ok",
                f"{expired} exemption(s) expired, {retired} profile(s) on retired jurisdictions",
                expired_exemptions=expired,
                retired_jurisdiction_profiles=retired,
            )
        )
    return checks
