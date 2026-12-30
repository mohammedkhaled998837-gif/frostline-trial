"""Charge line builders for the charge preview.

Split out of :mod:`frostline.billing_preview` (which owns pricing
a period); the public functions are re-exported from there, so
callers may import them from either module. All money is integer
cents, so a line amount is exact.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "charge_line",
    "handling_charge_lines",
]


def charge_line(
    kind: str,
    description: str,
    qty_units: int,
    unit_cents: int,
    *,
    amount_cents: int | None = None,
) -> dict[str, Any]:
    """One priced invoice line; the amount is exact integer cents.

    ``amount_cents`` overrides the qty-times-unit product for fixed
    lines (the minimum-charge top-up) that carry no quantity.
    """
    return {
        "kind": kind,
        "description": description,
        "qty_units": qty_units,
        "unit_cents": unit_cents,
        "amount_cents": qty_units * unit_cents if amount_cents is None else amount_cents,
    }


def handling_charge_lines(
    label: str,
    accrual: dict[str, Any],
    handling: dict[str, Any],
    card: dict[str, Any],
    *,
    card_name: str = "",
) -> list[dict[str, Any]]:
    """The four storage/handling lines for one priced period segment.

    The plain preview and the prorated preview price the same four
    quantities; only the description suffix differs (prorated
    segments name the card that priced them). Zero-quantity lines
    are included here and filtered by the caller, so segment
    breakdowns can show what did not bill.
    """
    suffix = f", {card_name}" if card_name else ""
    named = f" ({card_name})" if card_name else ""
    return [
        charge_line(
            "storage",
            f"Storage {label} ({accrual['unit_days']} unit-days{suffix})",
            int(accrual["unit_days"]),
            int(card["storage_cents_per_unit_day"]),
        ),
        charge_line(
            "receiving",
            f"Receiving {label}{named}",
            int(handling["receiving_units"]),
            int(card["receiving_cents_per_unit"]),
        ),
        charge_line(
            "picking",
            f"Picking {label}{named}",
            int(handling["picking_units"]),
            int(card["picking_cents_per_unit"]),
        ),
        charge_line(
            "shipping",
            f"Shipping {label}{named}",
            int(handling["shipped_orders"]),
            int(card["shipping_cents_per_order"]),
        ),
    ]
