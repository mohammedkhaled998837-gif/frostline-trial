"""Settlement lines: a correction of an earlier month on a later draft.

Hand numbers: every month is billed at a 500.00 minimum with 10%
tax, so each draft totals 550.00. A settlement of -5.50 gives net
494.50, tax 49.45, total 543.95; one of +7.00 gives net 507.00,
tax 50.70, total 557.70. The month's own service lines and its
top-up stay as they were.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from billing_helpers import make_card, seed_customer, seed_lot, seed_movement
from frostline import billing_invoices
from frostline.errors import StateError, ValidationError


def floored_month(conn: sqlite3.Connection, start: str, end: str) -> dict[str, Any]:
    return billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start=start, period_end=end
    )


@pytest.fixture
def march(conn: sqlite3.Connection) -> dict[str, Any]:
    """January is issued; March is a draft held at the minimum."""
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 10, "2026-01-01")
    make_card(
        conn,
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=0,
        shipping_cents_per_order=0,
        min_charge_cents=50000,
        tax_rate_bps=1000,
    )
    january = floored_month(conn, "2026-01-01", "2026-01-31")
    billing_invoices.issue_invoice(conn, january["number"], issued_at="2026-01-31")
    draft = floored_month(conn, "2026-03-01", "2026-03-31")
    assert draft["total_cents"] == 55000
    return draft


def own_lines(invoice: dict[str, Any]) -> list[tuple[str, int]]:
    return [
        (line["kind"], line["amount_cents"])
        for line in invoice["lines"]
        if line["kind"] != "adjustment"
    ]


@pytest.mark.parametrize(
    ("amount", "figures"),
    [(-550, (49450, 4945, 54395)), (700, (50700, 5070, 55770))],
)
def test_settlement_stands_outside_the_minimum(
    conn: sqlite3.Connection, march: dict[str, Any], amount: int, figures: tuple[int, int, int]
) -> None:
    settled = billing_invoices.add_adjustment(
        conn,
        march["number"],
        amount_cents=amount,
        description="Settlement for January",
        choice="settlement",
    )
    assert (settled["subtotal_cents"], settled["tax_cents"], settled["total_cents"]) == figures
    assert own_lines(settled) == own_lines(march)
    # A later service correction moves the top-up, not the settlement.
    corrected = billing_invoices.add_adjustment(
        conn,
        march["number"],
        amount_cents=-1000,
        description="One day less",
        choice="correction",
    )
    assert corrected["total_cents"] == figures[2]


def test_floored_draft_without_a_choice_names_the_settlement(
    conn: sqlite3.Connection, march: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError, match="--choice settlement if it corrects"):
        billing_invoices.add_adjustment(
            conn, march["number"], amount_cents=-550, description="For January"
        )


def test_refusal_names_the_first_month_without_an_issued_invoice(
    conn: sqlite3.Connection, march: dict[str, Any]
) -> None:
    january = "INV-2026-0001"

    def refusal() -> str:
        with pytest.raises(StateError) as caught:
            billing_invoices.add_adjustment(
                conn, january, amount_cents=700, description="Forgotten"
            )
        return str(caught.value)

    february = floored_month(conn, "2026-02-01", "2026-02-28")
    # A draft still takes the line, so February is named while it is one.
    assert "--start 2026-02-01 --end 2026-02-28" in refusal()
    billing_invoices.issue_invoice(conn, february["number"], issued_at="2026-02-28")
    assert "--start 2026-03-01 --end 2026-03-31" in refusal()
    billing_invoices.issue_invoice(conn, march["number"], issued_at="2026-03-31")
    text = refusal()
    assert "--start 2026-04-01 --end 2026-04-30" in text
    assert (
        "adjust <next-invoice-number> +7.00 "
        f'--description "Settlement 2026-04-01 for {january}" --choice settlement`'
    ) in text
