"""Charge preview: pricing a period without persisting anything.

Split out of :mod:`frostline.billing` (which owns storage accrual
and handling quantities) to keep both files focused. The public
pricing functions are re-exported from ``billing``, so callers may
import them from either module.

All money is integer cents and tax rates are basis points, so a
preview is exact and reproducible from the movement ledger. The
preview prices storage accrual and handling quantities from
``billing`` with the resolved rate card (or contract tier rates),
then adds tempering, detention, and shortfall lines, the minimum
charge top-up, tax, and currency conversion. The charge line
builders live in :mod:`frostline.billing_preview_lines` and the
billable-line assembly in :mod:`frostline.billing_preview_assembly`;
both are re-exported from here.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import contracts, currency
from frostline.billing import handling_quantities, storage_accrual
from frostline.billing_rates import (
    get_customer,
    get_rate_card,
    preview_period,
    resolve_rate_card,
)
from frostline.errors import StateError, ValidationError
from frostline.money import format_money
from frostline.timeutil import format_date

__all__ = [
    "charge_line",
    "handling_charge_lines",
    "preview_charges",
]


def preview_charges(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    period_start: str,
    period_end: str,
    rate_card_id: int | None = None,
) -> dict[str, Any]:
    """Price a period without persisting anything.

    The rate card is resolved as of the period start, so the terms in
    force when the period began price the whole period; a card that
    starts mid-period applies from the next period. Pass
    ``rate_card_id`` to price with a specific card instead. The
    minimum charge tops the subtotal up only when there was billable
    activity; an idle period prices at zero rather than inventing a
    fee for storing nothing. An open period previews as an estimate
    stored until today only (``estimate``, ``estimate_through``,
    ``requested_period_end``, and ``last_billable_day`` say so, and
    ``period_end`` is the priced end); generating it is refused
    until the period has finished.

    When an active customer contract covers the whole period and the
    stored unit-days reach a volume tier, the tier's rates override
    the card field by field (see ``contracts.resolve_contract_rates``);
    the preview names the contract and tier that priced it. Naming
    ``rate_card_id`` explicitly is an operator override and skips
    contract pricing entirely.
    """
    start, end, estimate = preview_period(period_start, period_end)
    if rate_card_id is not None:
        card = get_rate_card(conn, rate_card_id)
        if not card["active"]:
            raise StateError(f"rate card {rate_card_id} ({card['name']}) is inactive")
        customer = get_customer(conn, customer_code)
        if card["customer_id"] is not None and int(card["customer_id"]) != int(customer["id"]):
            raise ValidationError(
                f"rate card {rate_card_id} belongs to customer {card['customer_code']}, "
                f"not {customer['code']}"
            )
        # An explicit card still has to cover the period start, the
        # same rule resolve_rate_card applies; otherwise an expired
        # card could price a current period by being named directly.
        if str(card["effective_from"]) > format_date(start) or (
            card["effective_to"] and str(card["effective_to"]) < format_date(start)
        ):
            raise StateError(
                f"rate card {rate_card_id} ({card['name']}) is effective "
                f"{card['effective_from']} to {card['effective_to'] or 'open-ended'} "
                f"and does not cover the period start {format_date(start)}"
            )
    else:
        card = resolve_rate_card(conn, customer_code=customer_code, on_date=format_date(start))
    accrual = storage_accrual(
        conn,
        customer_code=customer_code,
        period_start=format_date(start),
        period_end=format_date(end),
    )
    handling = handling_quantities(
        conn,
        customer_code=customer_code,
        period_start=format_date(start),
        period_end=format_date(end),
    )
    # An active contract covering the whole period reprices the card
    # field by field when the stored volume reaches a tier; below the
    # first threshold (or with an explicitly named card) the card
    # prices the period unchanged.
    contract_pricing: dict[str, Any] | None = None
    if rate_card_id is None:
        contract_pricing = contracts.resolve_contract_rates(
            conn,
            customer_id=int(get_customer(conn, customer_code)["id"]),
            period_start=start,
            period_end=end,
            unit_days=int(accrual["unit_days"]),
        )
    if contract_pricing is not None:
        card = dict(card)
        for field, rate in contract_pricing["rates"].items():
            if rate is not None:
                card[field] = int(rate)
    assembly = _preview_assembly(
        conn,
        customer_code=customer_code,
        start=start,
        end=end,
        accrual=accrual,
        handling=handling,
        card=card,
    )
    # The card's assigned currency (or the base currency) prices the
    # invoice; the base equivalent is stated at the FX rate covering
    # the period end. Unassigned cards on a database without
    # currencies carry None fields and price as they always have.
    preview_fx = currency.preview_currency(
        conn,
        rate_card_ids=[int(card["id"])],
        on_date=end,
        subtotal_cents=assembly.subtotal,
        tax_cents=assembly.tax_amount,
    )
    return {
        "customer_code": accrual["customer_code"],
        "period_start": format_date(start),
        "period_end": format_date(end),
        **estimate,
        "rate_card_id": card["id"],
        "rate_card_name": card["name"],
        "contract_number": (contract_pricing["contract_number"] if contract_pricing else None),
        "contract_tier_min_unit_days": (
            contract_pricing["tier_min_unit_days"] if contract_pricing else None
        ),
        "tax_rate_bps": assembly.tax_rate_bps,
        "min_charge_cents": int(card["min_charge_cents"]),
        "tax_jurisdiction_code": (
            assembly.computed_tax["jurisdiction_code"] if assembly.computed_tax else None
        ),
        "tax_exempt": bool(assembly.computed_tax["exempt"]) if assembly.computed_tax else False,
        "tax_breakdown": assembly.tax_breakdown,
        **preview_fx,
        "unit_days": accrual["unit_days"],
        "receiving_units": handling["receiving_units"],
        "picking_units": handling["picking_units"],
        "shipped_orders": handling["shipped_orders"],
        "tempering_jobs": assembly.tempering_jobs,
        "tempering_cents": sum(int(job["charge_cents"]) for job in assembly.tempering_jobs),
        "detention_appointments": assembly.detention_appointments,
        "detention_cents": sum(
            int(appt["charge_cents"]) for appt in assembly.detention_appointments
        ),
        "shortfall_contract_months": assembly.shortfall_months,
        "shortfall_cents": sum(int(month["charge_cents"]) for month in assembly.shortfall_months),
        "lines": assembly.billable,
        "subtotal_cents": assembly.subtotal,
        "tax_cents": assembly.tax_amount,
        "total_cents": assembly.subtotal + assembly.tax_amount,
        "subtotal_display": format_money(assembly.subtotal),
        "tax_display": format_money(assembly.tax_amount),
        "total_display": format_money(assembly.subtotal + assembly.tax_amount),
        "lots": accrual["lots"],
    }


# Charge line builders and billable-line assembly, re-exported so
# callers keep one import; defined in billing_preview_lines and
# billing_preview_assembly. preview_charges above reads
# _preview_assembly back from this binding at call time, and
# billing reads charge_line/handling_charge_lines back from here
# at its own bottom import, so all three must bind before this
# module finishes loading.
from frostline.billing_preview_assembly import _preview_assembly as _preview_assembly  # noqa: E402, PLC0414
from frostline.billing_preview_lines import charge_line as charge_line  # noqa: E402, PLC0414
from frostline.billing_preview_lines import handling_charge_lines as handling_charge_lines  # noqa: E402, PLC0414
