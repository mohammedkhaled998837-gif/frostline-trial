"""Contract, detention, and tax findings for ``doctor``.

Split out of :mod:`frostline.backup_doctor_ops` alongside the
claims/waves/recall findings: every check is skipped when its
tables are absent, so older databases still get a report. Errors
mean the commercial data itself is inconsistent (overlapping
contract or tax-rule windows, a detention link that disagrees
with its appointment or payer, an invoice tax line whose tax is
not the exact half-up figure); warnings mean operations need
attention (contracts past their window still active, detention
unassigned or unbilled for weeks, exemptions expired).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import WINDOW_OVERLAP_SQL, _findings_context, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health verdict
# can never disagree about what stale means.
CONTRACT_EXPIRY_DAYS = 30
DETENTION_STALE_DAYS = 30

# Settled positive detention: departed past the window end at a
# positive rate is at least one started minute of detention.
_DETENTION_OWED = (
    "a.status = 'completed' AND a.departed_at != '' "
    "AND a.departed_at > a.window_end "
    "AND a.detention_rate_cents_per_minute > 0"
)
_PAYER = "COALESCE(assign.customer_id, receipts.customer_id, orders.customer_id)"
_PAYER_JOINS = (
    "LEFT JOIN dock_detention_assignments assign "
    "ON assign.appointment_id = a.id "
    "LEFT JOIN receipts ON a.reference_kind = 'receipt' "
    "AND receipts.reference = a.reference_code "
    "LEFT JOIN orders ON a.reference_kind = 'order' "
    "AND orders.reference = a.reference_code"
)


def commercial_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Contract, detention billing, and tax findings."""

    check, _now, today = _findings_context(conn, add, moment)
    if _table_exists(conn, "customer_contracts"):
        check(
            "error",
            "contract_window_overlap",
            "customers with overlapping draft or active contracts",
            "SELECT COUNT(*) FROM customer_contracts a "
            "JOIN customer_contracts b ON b.customer_id = a.customer_id "
            "AND b.id > a.id "
            "WHERE a.status IN ('draft', 'active') "
            "AND b.status IN ('draft', 'active') "
            "AND a.valid_from <= b.valid_to "
            "AND b.valid_from <= a.valid_to",
        )
        check(
            "warning",
            "contract_active_past_window",
            "active contracts whose window has already ended",
            "SELECT COUNT(*) FROM customer_contracts WHERE status = 'active' AND valid_to < ?",
            (today,),
        )
        check(
            "warning",
            "contract_expiring_soon",
            "active contracts ending within 30 days",
            "SELECT COUNT(*) FROM customer_contracts "
            "WHERE status = 'active' AND valid_to >= ? AND valid_to <= ?",
            (today, format_ts(moment + timedelta(days=CONTRACT_EXPIRY_DAYS))[:10]),
        )
        check(
            "warning",
            "contract_draft_stale",
            "draft contracts untouched for over 30 days",
            "SELECT COUNT(*) FROM customer_contracts WHERE status = 'draft' AND updated_at < ?",
            (format_ts(moment - timedelta(days=CONTRACT_EXPIRY_DAYS)),),
        )

    if _table_exists(conn, "dock_detention_billing"):
        stale = format_ts(moment - timedelta(days=DETENTION_STALE_DAYS))
        check(
            "error",
            "detention_link_mismatch",
            "detention links disagreeing with their appointment charge",
            "SELECT COUNT(*) FROM dock_detention_billing b "
            "JOIN dock_appointments a ON a.id = b.appointment_id "
            "WHERE a.status != 'completed' "
            "OR b.charge_cents != b.detention_minutes "
            "* a.detention_rate_cents_per_minute",
        )
        check(
            "error",
            "detention_link_wrong_payer",
            "active detention links billed to a customer who is not the payer",
            "SELECT COUNT(*) FROM dock_detention_billing b "  # noqa: S608
            "JOIN dock_appointments a ON a.id = b.appointment_id "
            "JOIN invoices i ON i.id = b.invoice_id "
            f"{_PAYER_JOINS} "
            f"WHERE b.released_at = '' AND i.status != 'void' "
            f"AND ({_PAYER} IS NULL OR i.customer_id != {_PAYER})",
        )
        check(
            "warning",
            "detention_link_void_invoice",
            "active detention links on void invoices awaiting release",
            "SELECT COUNT(*) FROM dock_detention_billing b "
            "JOIN invoices i ON i.id = b.invoice_id "
            "WHERE b.released_at = '' AND i.status = 'void'",
        )
        check(
            "warning",
            "detention_unassigned_stale",
            "settled detention with no payer for over 30 days",
            "SELECT COUNT(*) FROM dock_appointments a "  # noqa: S608
            f"{_PAYER_JOINS} "
            f"WHERE {_DETENTION_OWED} AND {_PAYER} IS NULL "
            "AND a.departed_at < ? "
            "AND NOT EXISTS (SELECT 1 FROM dock_detention_billing b "
            "JOIN invoices i ON i.id = b.invoice_id "
            "WHERE b.appointment_id = a.id AND b.released_at = '' "
            "AND i.status != 'void')",
            (stale,),
        )
        check(
            "warning",
            "detention_unbilled_stale",
            "settled detention unbilled for over 30 days",
            "SELECT COUNT(*) FROM dock_appointments a "  # noqa: S608
            f"{_PAYER_JOINS} "
            f"WHERE {_DETENTION_OWED} AND {_PAYER} IS NOT NULL "
            "AND a.departed_at < ? "
            "AND NOT EXISTS (SELECT 1 FROM dock_detention_billing b "
            "JOIN invoices i ON i.id = b.invoice_id "
            "WHERE b.appointment_id = a.id AND b.released_at = '' "
            "AND i.status != 'void')",
            (stale,),
        )

    if _table_exists(conn, "tax_jurisdictions"):
        check(
            "error",
            "tax_rule_window_overlap",
            "active tax rules overlapping for one jurisdiction and kind",
            "SELECT COUNT(*) FROM tax_rules a "  # noqa: S608 - fixed overlap fragment
            "JOIN tax_rules b ON b.jurisdiction_id = a.jurisdiction_id "
            "AND b.charge_kind = a.charge_kind AND b.id > a.id "
            "WHERE a.status = 'active' AND b.status = 'active' "
            f"AND {WINDOW_OVERLAP_SQL}",
        )
        check(
            "error",
            "invoice_tax_line_mismatch",
            "invoice tax lines whose tax is not the exact half-up figure",
            "SELECT COUNT(*) FROM invoice_tax_lines "
            "WHERE source != 'exempt' AND taxable_cents >= 0 "
            "AND tax_cents != (taxable_cents * rate_bps + 5000) / 10000",
        )
        check(
            "warning",
            "tax_exemption_expired",
            "customer exemptions whose certificate has expired",
            "SELECT COUNT(*) FROM customer_tax_profiles "
            "WHERE exempt = 1 AND exemption_expires_on < ?",
            (today,),
        )
        check(
            "warning",
            "tax_profile_retired_jurisdiction",
            "customer profiles pointing at retired jurisdictions",
            "SELECT COUNT(*) FROM customer_tax_profiles p "
            "JOIN tax_jurisdictions j ON j.id = p.jurisdiction_id "
            "WHERE j.status = 'retired'",
        )
