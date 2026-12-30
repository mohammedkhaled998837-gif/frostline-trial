"""Price-change proration preview for the recurring billing run.

Split from :mod:`frostline.billing_extras_runs` at the preview seam
and re-exported there. Round 1 pricing resolves one rate card as of
the period start, so a price rise agreed mid-period only bites next
period. Sometimes the agreement says otherwise: the new price
applies from its effective date. ``preview_charges_prorated`` splits
the period at every date where the resolved card changes and prices
each segment with the card in force during it: storage accrual is
reconstructed per segment, handling is priced by the segment in
which it happened, the minimum charge floors the whole period once
at period-end terms, and tax is computed per segment and summed.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import billing, contracts, currency, tax_billing
from frostline.billing_fixed_charges import fixed_charges
from frostline.billing_proration import _minimum_top_up, _segments, _shortfall_fixed
from frostline.billing_rates import preview_period
from frostline.money import format_money
from frostline.timeutil import format_date


def preview_charges_prorated(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    period_start: str,
    period_end: str,
) -> dict[str, Any]:
    """Price a period segment by segment across rate-card changes.

    With no mid-period change this returns the same totals as
    ``billing.preview_charges``; the extra ``segments`` breakdown
    shows exactly which card priced which days either way. An open
    period previews as an estimate stored until today only, exactly
    like the plain preview.
    """
    start, end, estimate = preview_period(period_start, period_end, max_days=None)
    segments = _segments(conn, customer_code=customer_code, start=start, end=end)
    # Contract tiers price whole-period volume (see contracts);
    # segmenting for card changes must not drop the tier.
    contract_pricing, segments = contracts.price_segments(
        conn,
        customer_id=int(billing.get_customer(conn, customer_code)["id"]),
        period_start=start,
        period_end=end,
        unit_days=int(
            billing.storage_accrual(
                conn,
                customer_code=customer_code,
                period_start=format_date(start),
                period_end=format_date(end),
            )["unit_days"]
        ),
        segments=segments,
    )

    lines: list[dict[str, Any]] = []
    segment_rows: list[dict[str, Any]] = []
    subtotal = 0
    tax = 0
    customer_id = int(billing.get_customer(conn, customer_code)["id"])
    tax_entries: list[dict[str, Any]] = []
    tax_profile: dict[str, Any] | None = None

    def tax_group(group: list[dict[str, Any]], on_date: date, fallback: int) -> int:
        nonlocal tax_profile
        amount, entries, computed = tax_billing.tax_for_lines(
            conn,
            customer_id=customer_id,
            lines=group,
            on_date=on_date,
            fallback_bps=fallback,
        )
        tax_entries.extend(entries)
        tax_profile = computed or tax_profile
        return amount

    total_unit_days = 0
    total_receiving = 0
    total_picking = 0
    total_shipped = 0
    for segment_start, segment_end, card in segments:
        label = f"{format_date(segment_start)} to {format_date(segment_end)}"
        accrual = billing.storage_accrual(
            conn,
            customer_code=customer_code,
            period_start=format_date(segment_start),
            period_end=format_date(segment_end),
        )
        handling = billing.handling_quantities(
            conn,
            customer_code=customer_code,
            period_start=format_date(segment_start),
            period_end=format_date(segment_end),
        )
        segment_lines = billing.handling_charge_lines(
            label, accrual, handling, card, card_name=str(card["name"])
        )
        billable = [line for line in segment_lines if line["qty_units"] > 0]
        segment_subtotal = sum(line["amount_cents"] for line in billable)
        segment_tax = tax_group(billable, segment_end, int(card["tax_rate_bps"]))
        lines.extend(billable)
        subtotal += segment_subtotal
        tax += segment_tax
        total_unit_days += int(accrual["unit_days"])
        total_receiving += int(handling["receiving_units"])
        total_picking += int(handling["picking_units"])
        total_shipped += int(handling["shipped_orders"])
        segment_rows.append(
            {
                "period_start": format_date(segment_start),
                "period_end": format_date(segment_end),
                "rate_card_id": card["id"],
                "rate_card_name": card["name"],
                "tax_rate_bps": card["tax_rate_bps"],
                "unit_days": accrual["unit_days"],
                "receiving_units": handling["receiving_units"],
                "picking_units": handling["picking_units"],
                "shipped_orders": handling["shipped_orders"],
                "subtotal_cents": segment_subtotal,
                "tax_cents": segment_tax,
            }
        )

    # Charges fixed at completion/departure price whole alongside
    # the segments (see billing_fixed_charges); the minimum below then
    # floors the combined subtotal once.
    final_card = segments[-1][2]
    (
        fixed_lines,
        tempering_jobs,
        tempering_cents,
        detention_appointments,
        detention_cents,
        fixed_tax,
    ) = fixed_charges(
        conn,
        customer_id=customer_id,
        start=start,
        end=end,
        final_bps=int(final_card["tax_rate_bps"]),
        tax_group=tax_group,
    )
    lines.extend(fixed_lines)
    subtotal += tempering_cents + detention_cents
    tax += fixed_tax

    shortfall_lines, shortfall_months, shortfall_cents, shortfall_tax = _shortfall_fixed(
        conn,
        customer_id=customer_id,
        start=start,
        end=end,
        final_bps=int(final_card["tax_rate_bps"]),
        tax_group=tax_group,
    )
    lines.extend(shortfall_lines)
    subtotal += shortfall_cents
    tax += shortfall_tax

    subtotal, minimum_tax = _minimum_top_up(
        lines,
        subtotal=subtotal,
        min_charge_cents=int(final_card["min_charge_cents"]),
        start=start,
        end=end,
        final_bps=int(final_card["tax_rate_bps"]),
        tax_group=tax_group,
    )
    tax += minimum_tax

    tax_rates = {int(segment["tax_rate_bps"]) for segment in segment_rows}
    # Every segment card must price in one currency (see
    # currency.preview_currency); the base equivalent is stated at
    # the FX rate covering the period end, as in the plain preview.
    return {
        "customer_code": billing.get_customer(conn, customer_code)["code"],
        "period_start": format_date(start),
        "period_end": format_date(end),
        **estimate,
        "prorated": len(segment_rows) > 1,
        "segments": segment_rows,
        "contract_number": (contract_pricing["contract_number"] if contract_pricing else None),
        "contract_tier_min_unit_days": (
            contract_pricing["tier_min_unit_days"] if contract_pricing else None
        ),
        # A single blended rate only exists when every segment shares
        # one and no tax profile priced per kind.
        "tax_rate_bps": (tax_rates.pop() if len(tax_rates) == 1 and tax_profile is None else None),
        "min_charge_cents": int(final_card["min_charge_cents"]),
        "tax_jurisdiction_code": tax_profile["jurisdiction_code"] if tax_profile else None,
        "tax_exempt": bool(tax_profile["exempt"]) if tax_profile else False,
        "tax_breakdown": tax_billing.merge_breakdown(tax_entries),
        **currency.preview_currency(
            conn,
            rate_card_ids=[int(segment["rate_card_id"]) for segment in segment_rows],
            on_date=end,
            subtotal_cents=subtotal,
            tax_cents=tax,
        ),
        "unit_days": total_unit_days,
        "receiving_units": total_receiving,
        "picking_units": total_picking,
        "shipped_orders": total_shipped,
        "tempering_jobs": tempering_jobs,
        "tempering_cents": tempering_cents,
        "detention_appointments": detention_appointments,
        "detention_cents": detention_cents,
        "shortfall_contract_months": shortfall_months,
        "shortfall_cents": shortfall_cents,
        "lines": lines,
        "subtotal_cents": subtotal,
        "tax_cents": tax,
        "total_cents": subtotal + tax,
        "subtotal_display": format_money(subtotal),
        "tax_display": format_money(tax),
        "total_display": format_money(subtotal + tax),
    }
