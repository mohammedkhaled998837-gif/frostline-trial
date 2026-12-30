"""Billable-line assembly and tax for the charge preview.

Split out of :mod:`frostline.billing_preview` (which owns pricing
a period) to keep both files focused; the helper here is
re-exported from there, so callers keep one import. Assembly
prices the storage/handling lines from the resolved card, adds
tempering, detention, and shortfall lines and the minimum charge
top-up, then computes tax. All money is integer cents and tax
rates are basis points, so the result is exact.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any, NamedTuple

from frostline import detention_billing, shortfall_billing, tax, tempering_billing
from frostline.billing_preview_lines import charge_line, handling_charge_lines
from frostline.billing_rates import get_customer
from frostline.money import tax_cents
from frostline.timeutil import format_date


class PreviewAssembly(NamedTuple):
    billable: list[dict[str, Any]]
    subtotal: int
    tempering_jobs: list[dict[str, Any]]
    detention_appointments: list[dict[str, Any]]
    shortfall_months: list[dict[str, Any]]
    computed_tax: dict[str, Any] | None
    tax_amount: int
    tax_rate_bps: int | None
    tax_breakdown: list[dict[str, object]]


def _preview_assembly(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    start: date,
    end: date,
    accrual: dict[str, Any],
    handling: dict[str, Any],
    card: dict[str, Any],
) -> PreviewAssembly:
    """Assemble the billable lines and tax for one priced period.

    Returns the billable lines, the subtotal after any minimum
    charge top-up, the tempering jobs, detention appointments, and
    shortfall months the lines claim, and the computed tax with
    its amount, rate, and breakdown.
    """
    period_label = f"{format_date(start)} to {format_date(end)}"
    lines = handling_charge_lines(period_label, accrual, handling, card)
    billable = [line for line in lines if line["qty_units"] > 0]
    # Completed tempering jobs finished in the period price alongside
    # storage and handling, before the minimum and tax, so a
    # job-only period still bills and the minimum floors the whole
    # invoice rather than the storage part alone. The job references
    # ride along in the preview; claiming them happens when the
    # invoice persists, never during a preview.
    customer_id = int(get_customer(conn, customer_code)["id"])
    tempering_lines, tempering_jobs = tempering_billing.tempering_charge_lines(
        conn,
        customer_id=customer_id,
        period_start=start,
        period_end=end,
    )
    billable.extend(tempering_lines)
    # Settled dock detention whose payer resolves to this customer
    # prices the same way: fixed at departure, claimed on persist,
    # never prorated. Unassigned detention prices nowhere until an
    # operator assigns it (see detention_billing).
    detention_lines, detention_appointments = detention_billing.detention_charge_lines(
        conn,
        customer_id=customer_id,
        period_start=start,
        period_end=end,
    )
    billable.extend(detention_lines)
    # Settled contract commitment shortfall prices the same way:
    # fixed when the covered month fully elapsed, claimed on
    # persist, never prorated. A month still running and a fee no
    # rate can price yet both stay off the invoice (see
    # shortfall_billing).
    shortfall_lines, shortfall_months = shortfall_billing.shortfall_charge_lines(
        conn,
        customer_id=customer_id,
        period_start=start,
        period_end=end,
    )
    billable.extend(shortfall_lines)
    subtotal = sum(line["amount_cents"] for line in billable)
    minimum_top_up = 0
    if billable and 0 <= subtotal < int(card["min_charge_cents"]):
        minimum_top_up = int(card["min_charge_cents"]) - subtotal
        billable.append(
            charge_line(
                "minimum",
                f"Minimum charge top-up {period_label}",
                0,
                0,
                amount_cents=minimum_top_up,
            )
        )
        subtotal += minimum_top_up
    # A customer tax profile prices tax by jurisdiction rule per
    # charge kind as of the period end; without one, tax is the
    # rate-card rate on the subtotal exactly as before.
    computed_tax = tax.compute_tax(
        conn,
        customer_id=customer_id,
        lines=billable,
        on_date=end,
        fallback_bps=int(card["tax_rate_bps"]),
    )
    if computed_tax is None:
        tax_amount = tax_cents(subtotal, int(card["tax_rate_bps"]))
        tax_rate_bps: int | None = int(card["tax_rate_bps"])
        tax_breakdown: list[dict[str, object]] = []
    else:
        tax_amount = int(computed_tax["tax_cents"])
        # No single blended rate exists under per-kind rules.
        tax_rate_bps = None
        tax_breakdown = list(computed_tax["breakdown"])
    return PreviewAssembly(
        billable=billable,
        subtotal=subtotal,
        tempering_jobs=tempering_jobs,
        detention_appointments=detention_appointments,
        shortfall_months=shortfall_months,
        computed_tax=computed_tax,
        tax_amount=tax_amount,
        tax_rate_bps=tax_rate_bps,
        tax_breakdown=tax_breakdown,
    )
