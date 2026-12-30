"""Billing contract commitment shortfall fees, charge once per month.

A committed-volume contract settles one shortfall fee per calendar
month: committed unit-days for the days the contract covers that
month, minus the unit-days actually stored, priced at the
applicable storage rate times the contract's fee basis points (see
``contracts_reports.shortfall_report``, the one place that
arithmetic lives). This module turns those settled fees into
invoice lines, mirroring the tempering and detention billing
pattern:

* :func:`shortfall_charge_lines` is the read-only half billing
  previews call. A contract-month joins a preview when its covered
  window has fully elapsed (window end before today UTC, so the
  actuals can no longer move) and that window end falls inside the
  billing period -- the same period-membership rule detention
  applies to departure dates. A month still running is never
  priced early: billing it on partial actuals would lock a wrong
  fee behind the charge-once guard.
* :func:`claim_shortfall_charges` is the write half inside the
  invoice-generation transaction, re-deriving every fee under the
  write lock and refusing anything that moved.
* :func:`release_shortfall_charges` is the explicit cleanup after
  an invoice void; a void invoice's months are billable again even
  without it, exactly as for tempering and detention.

Only active and expired contracts settle fees: a draft never bound
anyone and a terminated contract's commitment ended with it, the
same rule the shortfall report applies. A fulfilled month (or a
zero fee rate) prices at zero, is counted in previews, and is
never linked. A month whose fee cannot be priced -- shortfall
exists but neither a tier nor a rate card prices storage -- is
reported as unpriced and billed nowhere until a rate exists,
rather than inventing a number. Databases predating the contracts
or shortfall tables price no shortfall lines at all, so storage
billing keeps working there.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from typing import Any

from frostline.billing_charge_links import release_charge_links
from frostline.errors import ValidationError
from frostline.shortfall_billing_schema import (
    require_shortfall_billing_schema,
    shortfall_billing_present,
)
from frostline.timeutil import today_utc
from frostline.validation import require_positive_int


def shortfall_charge_lines(
    conn: sqlite3.Connection,
    *,
    customer_id: int,
    period_start: date,
    period_end: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Invoice lines plus contract-month references for a billing preview.

    Read-only and safe on a pre-contracts database (returns empty).
    The references travel inside the preview dict so the claim step
    knows exactly which contract-months the priced lines belong to.
    """
    if not shortfall_billing_present(conn):
        return [], []
    checked_customer = require_positive_int(customer_id, field="customer id")
    for value, field in ((period_start, "period start"), (period_end, "period end")):
        if isinstance(value, datetime) or not isinstance(value, date):
            raise ValidationError(f"{field} must be a calendar date, got {value!r}")
    entries = _settled_charges(
        conn,
        customer_id=checked_customer,
        period_start=period_start,
        period_end=period_end,
        through=today_utc(),
    )
    billable = [e for e in entries if e["fee_cents"] is not None and int(e["fee_cents"]) > 0]
    lines = [_charge_line(entry) for entry in billable]
    references = [
        {
            "contract_id": int(entry["contract_id"]),
            "contract_number": str(entry["contract_number"]),
            "month": str(entry["month"]),
            "shortfall_unit_days": int(entry["shortfall_unit_days"]),
            "charge_cents": int(entry["fee_cents"]),
            "window_end": str(entry["window_end"]),
        }
        for entry in billable
    ]
    return lines, references


def release_shortfall_charges(
    conn: sqlite3.Connection,
    *,
    invoice_number: str,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Release a void invoice's shortfall charges for rebilling.

    Explicit cleanup after a void; the next billing preview would
    pick the months up anyway, but releasing now keeps the
    unbilled report honest in the meantime. A live invoice's
    charges are never released here -- void the invoice first.
    """
    require_shortfall_billing_schema(conn)
    return release_charge_links(
        conn,
        link_table="contract_shortfall_billing",
        charge_label="shortfall charges",
        released_key="released_contract_months",
        audit_action="contract.shortfall_released",
        audit_detail_key="contract_months",
        invoice_number=invoice_number,
        reason=reason,
        actor=actor,
    )


# Claim machinery, re-exported so callers keep one import;
# defined in shortfall_billing_claim.
from frostline.shortfall_billing_claim import _audit_invoice as _audit_invoice  # noqa: E402, I001, PLC0414
from frostline.shortfall_billing_claim import (  # noqa: E402
    _claim_in_transaction as _claim_in_transaction,  # noqa: PLC0414
)
from frostline.shortfall_billing_claim import claim_shortfall_charges  # noqa: E402

# Settled-charge derivation, re-exported so callers keep one
# import; defined in shortfall_billing_settled. Imported before
# the reports below, which read _charge_line/_settled_charges
# from this module.
from frostline.shortfall_billing_settled import _MAX_SCAN_MONTHS as _MAX_SCAN_MONTHS  # noqa: E402, PLC0414
from frostline.shortfall_billing_settled import _active_links as _active_links  # noqa: E402, PLC0414
from frostline.shortfall_billing_settled import _charge_line as _charge_line  # noqa: E402, PLC0414
from frostline.shortfall_billing_settled import _contract_months as _contract_months  # noqa: E402, PLC0414
from frostline.shortfall_billing_settled import _fee_report as _fee_report  # noqa: E402, PLC0414
from frostline.shortfall_billing_settled import _month_label as _month_label  # noqa: E402, PLC0414
from frostline.shortfall_billing_settled import _settled_charges as _settled_charges  # noqa: E402, PLC0414
from frostline.shortfall_billing_settled import _shift_month as _shift_month  # noqa: E402, PLC0414

# Read-only operator reports, re-exported so callers keep one
# import; defined in shortfall_billing_reports (500-line cap).
from frostline.shortfall_billing_reports import (  # noqa: E402
    billed_shortfall,
    preview_shortfall_billing,
    unbilled_shortfall,
)

__all__ = [
    "billed_shortfall",
    "claim_shortfall_charges",
    "preview_shortfall_billing",
    "release_shortfall_charges",
    "shortfall_charge_lines",
    "unbilled_shortfall",
]
