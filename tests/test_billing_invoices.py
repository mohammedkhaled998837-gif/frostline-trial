"""Billing services: invoice lifecycle, payments, and reports.

Rate cards, accrual, and previews live in ``test_billing``;
shared seeds in ``billing_helpers``.
"""

from __future__ import annotations

import re
import sqlite3

import pytest

from billing_helpers import (
    NOW,
    issued_invoice,
    january_invoice,
    make_card,
    seed_customer,
    seed_lot,
    seed_movement,
)
from frostline import billing_invoices, billing_reports
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError


def settlement_guidance(amount: str) -> str:
    """Regex for the shared settlement-line guidance after the
    January 2026 invoice: February's invoice, dated in February,
    with the signed amount filled in or left as a placeholder."""
    signed_note = (
        " (signed: negative to credit, e.g. -5.50; positive to charge, e.g. +2.75)"
        if amount == "<signed-amount>"
        else ""
    )
    return re.escape(
        "record the correction as a dated settlement line on the next invoice instead: "
        "`frostline invoice generate ACME --start 2026-02-01 --end 2026-02-28` "
        "(skip if that draft already exists), then "
        f"`frostline invoice adjust <next-invoice-number> {amount} "
        '--description "Settlement 2026-02-01 for INV-2026-0001" --choice settlement`'
        f"{signed_note}, then "
        "`frostline invoice issue <next-invoice-number> --at 2026-02-28` "
        "so the settlement line is dated in 2026-02; "
        "do not also issue a credit note or refund for the same correction"
    )


# -- invoices --------------------------------------------------------


def test_generate_invoice_number_lines_and_totals(conn: sqlite3.Connection) -> None:
    invoice = january_invoice(conn)
    assert invoice["number"] == "INV-2026-0001"
    assert invoice["status"] == "draft"
    assert invoice["subtotal_cents"] == 29300
    assert invoice["tax_cents"] == 2930
    assert invoice["total_cents"] == 32230
    assert invoice["balance_cents"] == 32230
    assert invoice["tax_rate_bps"] == 1000
    assert [line["kind"] for line in invoice["lines"]] == [
        "storage",
        "receiving",
        "picking",
        "shipping",
    ]


def test_generate_rejects_overlap_and_empty_period(conn: sqlite3.Connection) -> None:
    january_invoice(conn)
    with pytest.raises(ConflictError, match="INV-2026-0001"):
        billing_invoices.generate_invoice(
            conn, customer_code="ACME", period_start="2026-01-15", period_end="2026-02-14"
        )
    forced = billing_invoices.generate_invoice(
        conn,
        customer_code="ACME",
        period_start="2026-01-15",
        period_end="2026-02-14",
        force=True,
    )
    assert forced["number"] == "INV-2026-0002"
    seed_customer(conn, "IDLE")
    with pytest.raises(ValidationError, match="nothing billable"):
        billing_invoices.generate_invoice(
            conn, customer_code="IDLE", period_start="2026-01-01", period_end="2026-01-31"
        )


def test_invoice_number_sequence_reconciles_existing(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, created_at) "
        "VALUES (?, 'INV-2026-0041', 'void', ?)",
        (customer_id, NOW),
    )
    conn.commit()
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 10, "2026-01-01")
    make_card(conn)
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert invoice["number"] == "INV-2026-0042"


def test_adjustment_recomputes_tax_at_original_rate(conn: sqlite3.Connection) -> None:
    invoice = january_invoice(conn)
    adjusted = billing_invoices.add_adjustment(
        conn, invoice["number"], amount_cents=-900, description="Goodwill credit"
    )
    assert adjusted["subtotal_cents"] == 28400
    assert adjusted["tax_cents"] == 2840
    assert adjusted["total_cents"] == 31240
    with pytest.raises(ValidationError, match="below zero"):
        billing_invoices.add_adjustment(
            conn, invoice["number"], amount_cents=-28401, description="Too much"
        )
    with pytest.raises(ValidationError, match="non-zero"):
        billing_invoices.add_adjustment(
            conn, invoice["number"], amount_cents=0, description="Nothing"
        )
    billing_invoices.issue_invoice(conn, invoice["number"], issued_at="2026-02-01")
    with pytest.raises(
        StateError, match=f"only draft invoices can be adjusted; {settlement_guidance('+1.00')}"
    ):
        billing_invoices.add_adjustment(
            conn, invoice["number"], amount_cents=100, description="Late fee"
        )
    unchanged = billing_invoices.get_invoice(conn, invoice["number"])
    assert unchanged["status"] == "issued"
    assert unchanged["total_cents"] == 31240


def test_adjustment_refloors_at_original_minimum(conn: sqlite3.Connection) -> None:
    # One unit received at 100.00 under a 500.00 minimum and 10% tax:
    # subtotal 500.00 (100.00 + 400.00 top-up), tax 50.00.
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 1, "2026-01-01")
    make_card(
        conn,
        storage_cents_per_unit_day=0,
        receiving_cents_per_unit=10000,
        picking_cents_per_unit=0,
        shipping_cents_per_order=0,
        min_charge_cents=50000,
        tax_rate_bps=1000,
    )
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    assert invoice["subtotal_cents"] == 50000
    assert invoice["tax_cents"] == 5000
    # The minimum later rises to 900.00; corrections still floor at
    # the original 500.00, so +10.00 of charges only shrinks the
    # top-up to 390.00 and -60.00 only grows it to 450.00.
    make_card(
        conn,
        name="February rise",
        effective_from="2026-02-01",
        storage_cents_per_unit_day=0,
        receiving_cents_per_unit=10000,
        picking_cents_per_unit=0,
        shipping_cents_per_order=0,
        min_charge_cents=90000,
        tax_rate_bps=1000,
    )
    adjusted = billing_invoices.add_adjustment(
        conn, invoice["number"], amount_cents=1000, description="Extra handling"
    )
    assert adjusted["subtotal_cents"] == 50000
    assert adjusted["tax_cents"] == 5000
    assert adjusted["total_cents"] == 55000
    adjusted = billing_invoices.add_adjustment(
        conn,
        invoice["number"],
        amount_cents=-6000,
        description="Qty correction",
        choice="correction",
    )
    assert adjusted["subtotal_cents"] == 50000
    assert adjusted["total_cents"] == 55000
    # Lifting the other lines past the floor removes the top-up:
    # 50.00 + 460.00 = 510.00, tax 51.00, no minimum line left.
    adjusted = billing_invoices.add_adjustment(
        conn, invoice["number"], amount_cents=46000, description="More handling"
    )
    assert adjusted["subtotal_cents"] == 51000
    assert adjusted["tax_cents"] == 5100
    assert adjusted["total_cents"] == 56100
    assert "minimum" not in [line["kind"] for line in adjusted["lines"]]


def test_adjustment_refloors_when_other_lines_go_negative(
    conn: sqlite3.Connection,
) -> None:
    # Hand numbers: one unit received at 0.00 under a 500.00 minimum
    # and 10% tax, so the draft is the 500.00 top-up alone. Two
    # +10.00 corrections shrink the top-up to 480.00 and the subtotal
    # stays 500.00. A -50.00 correction then takes the other lines
    # to -30.00 net; the top-up must grow to 530.00 and refloor the
    # subtotal at 500.00 (tax 50.00, total 550.00), not drop away
    # and leave -30.00 / -3.00 / -33.00. Crossing back above the
    # floor with +600.00 (other lines 570.00) removes the top-up:
    # subtotal 570.00, tax 57.00, total 627.00.
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 1, "2026-01-01")
    make_card(
        conn,
        storage_cents_per_unit_day=0,
        receiving_cents_per_unit=0,
        picking_cents_per_unit=0,
        shipping_cents_per_order=0,
        min_charge_cents=50000,
        tax_rate_bps=1000,
    )
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    assert invoice["subtotal_cents"] == 50000
    for amount in (1000, 1000):
        adjusted = billing_invoices.add_adjustment(
            conn, invoice["number"], amount_cents=amount, description="Extra handling"
        )
        assert adjusted["subtotal_cents"] == 50000
    adjusted = billing_invoices.add_adjustment(
        conn,
        invoice["number"],
        amount_cents=-5000,
        description="Qty correction",
        choice="correction",
    )
    assert adjusted["subtotal_cents"] == 50000
    assert adjusted["tax_cents"] == 5000
    assert adjusted["total_cents"] == 55000
    minimum = [line for line in adjusted["lines"] if line["kind"] == "minimum"]
    assert [line["amount_cents"] for line in minimum] == [53000]
    adjusted = billing_invoices.add_adjustment(
        conn, invoice["number"], amount_cents=60000, description="More handling"
    )
    assert adjusted["subtotal_cents"] == 57000
    assert adjusted["tax_cents"] == 5700
    assert adjusted["total_cents"] == 62700
    assert "minimum" not in [line["kind"] for line in adjusted["lines"]]


def test_discount_comes_off_the_minimum_floor_correction_does_not(
    conn: sqlite3.Connection,
) -> None:
    # Hand numbers: one unit received at 100.00 under a 500.00
    # minimum and 10% tax, so the draft subtotal is the 500.00 floor
    # (100.00 + 400.00 top-up), tax 50.00, total 550.00. A 60.00
    # discount comes off the floored total: net 440.00, tax 44.00,
    # total 484.00. A 60.00 service correction instead leaves the
    # floor in place: subtotal 500.00, total 550.00, and the result
    # says so and names the discount choice.
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 1, "2026-01-01")
    make_card(
        conn,
        storage_cents_per_unit_day=0,
        receiving_cents_per_unit=10000,
        picking_cents_per_unit=0,
        shipping_cents_per_order=0,
        min_charge_cents=50000,
        tax_rate_bps=1000,
    )
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    assert invoice["subtotal_cents"] == 50000
    assert invoice["tax_cents"] == 5000
    assert invoice["total_cents"] == 55000
    # No silent choice on a floored draft.
    with pytest.raises(ValidationError, match=r"--choice correction.*--choice discount"):
        billing_invoices.add_adjustment(
            conn, invoice["number"], amount_cents=-6000, description="Sixty off"
        )
    discounted = billing_invoices.add_adjustment(
        conn,
        invoice["number"],
        amount_cents=-6000,
        description="Loyalty discount",
        choice="discount",
    )
    assert discounted["subtotal_cents"] == 44000
    assert discounted["tax_cents"] == 4400
    assert discounted["total_cents"] == 48400
    # A later correction does not let the top-up swallow the discount.
    corrected_after = billing_invoices.add_adjustment(
        conn,
        invoice["number"],
        amount_cents=-1000,
        description="Qty correction",
        choice="correction",
    )
    assert corrected_after["subtotal_cents"] == 44000
    assert corrected_after["total_cents"] == 48400

    second = billing_invoices.generate_invoice(
        conn,
        customer_code="ACME",
        period_start="2026-01-01",
        period_end="2026-01-10",
        force=True,
    )
    assert second["subtotal_cents"] == 50000
    assert second["total_cents"] == 55000
    corrected = billing_invoices.add_adjustment(
        conn,
        second["number"],
        amount_cents=-6000,
        description="Qty correction",
        choice="correction",
    )
    assert corrected["subtotal_cents"] == 50000
    assert corrected["tax_cents"] == 5000
    assert corrected["total_cents"] == 55000
    assert "minimum charge floor" in corrected["adjustment_note"]
    assert "stays" in corrected["adjustment_note"]
    assert "550" in corrected["adjustment_note"]
    assert "--choice discount" in corrected["adjustment_note"]


def test_issue_sets_due_date_from_terms(conn: sqlite3.Connection) -> None:
    invoice = january_invoice(conn)
    issued = billing_invoices.issue_invoice(conn, invoice["number"].lower(), issued_at="2026-02-01")
    assert issued["status"] == "issued"
    assert issued["due_at"] == "2026-03-03"  # 30-day terms
    with pytest.raises(StateError, match="only a draft"):
        billing_invoices.issue_invoice(conn, invoice["number"])


def test_zero_invoice_issues_as_paid(conn: sqlite3.Connection) -> None:
    seed_customer(conn)
    make_card(conn)
    invoice = billing_invoices.generate_invoice(
        conn,
        customer_code="ACME",
        period_start="2026-01-01",
        period_end="2026-01-31",
        force=True,
    )
    issued = billing_invoices.issue_invoice(conn, invoice["number"], issued_at="2026-02-01")
    assert issued["status"] == "paid"
    assert issued["total_cents"] == 0


def test_void_rules(conn: sqlite3.Connection) -> None:
    invoice = january_invoice(conn)
    billing_invoices.issue_invoice(conn, invoice["number"], issued_at="2026-02-01")
    billing_invoices.record_payment(conn, invoice["number"], amount_cents=1000)
    with pytest.raises(
        StateError, match=f"refund them before voiding, or {settlement_guidance('<signed-amount>')}"
    ):
        billing_invoices.void_invoice(conn, invoice["number"])
    part_paid = billing_invoices.get_invoice(conn, invoice["number"])
    assert part_paid["status"] == "issued"
    assert part_paid["paid_cents"] == 1000
    assert part_paid["total_cents"] == invoice["total_cents"]
    billing_invoices.record_payment(
        conn, invoice["number"], amount_cents=invoice["total_cents"] - 1000
    )
    with pytest.raises(
        StateError, match=f"is paid and cannot be voided; {settlement_guidance('<signed-amount>')}"
    ):
        billing_invoices.void_invoice(conn, invoice["number"])
    paid = billing_invoices.get_invoice(conn, invoice["number"])
    assert paid["status"] == "paid"
    assert paid["paid_cents"] == invoice["total_cents"]
    assert paid["total_cents"] == invoice["total_cents"]
    # A 1.00 increase on the paid 322.30 invoice is refused the
    # same way, and the paid figures do not move.
    with pytest.raises(
        StateError,
        match=f"invoice {invoice['number']} is paid; only draft invoices "
        f"can be adjusted; {settlement_guidance('+1.00')}",
    ):
        billing_invoices.add_adjustment(
            conn, invoice["number"], amount_cents=100, description="Late fee"
        )
    still_paid = billing_invoices.get_invoice(conn, invoice["number"])
    assert still_paid["status"] == "paid"
    assert still_paid["total_cents"] == 32230
    assert still_paid["paid_cents"] == 32230


def test_paid_corrections_land_as_settlement_lines_on_next_invoice(
    conn: sqlite3.Connection,
) -> None:
    # Hand figures: 100 units received at 0.55 in January and again
    # in February, no other charges and no tax, so each month's
    # invoice is 55.00 before corrections. January is issued and
    # paid in January; a -5.50 correction down and a +2.75
    # correction up both belong on February's invoice, making it
    # 55.00 - 5.50 + 2.75 = 52.25, while January stays 55.00 paid.
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 100, "2026-01-01")
    make_card(
        conn,
        storage_cents_per_unit_day=0,
        receiving_cents_per_unit=55,
        picking_cents_per_unit=0,
        shipping_cents_per_order=0,
        min_charge_cents=0,
        tax_rate_bps=0,
    )
    january = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert january["total_cents"] == 5500
    billing_invoices.issue_invoice(conn, january["number"], issued_at="2026-01-31")
    billing_invoices.record_payment(
        conn, january["number"], amount_cents=5500, received_at="2026-01-31"
    )
    # Every refusal names the dated settlement line with the full
    # command, the signed amount filled in where it is known, and
    # none of them says to void the paid invoice first.
    with pytest.raises(
        StateError,
        match=f"is paid; only draft invoices can be adjusted; {settlement_guidance('-5.50')}",
    ):
        billing_invoices.add_adjustment(
            conn, january["number"], amount_cents=-550, description="Correction down"
        )
    with pytest.raises(
        StateError,
        match=f"is paid; only draft invoices can be adjusted; {settlement_guidance('+2.75')}",
    ):
        billing_invoices.add_adjustment(
            conn, january["number"], amount_cents=275, description="Correction up"
        )
    with pytest.raises(StateError, match=settlement_guidance("<signed-amount>")) as void_refusal:
        billing_invoices.void_invoice(conn, january["number"])
    assert "void it first" not in str(void_refusal.value)
    with pytest.raises(
        ConflictError, match=settlement_guidance("<signed-amount>")
    ) as regenerate_refusal:
        billing_invoices.generate_invoice(
            conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
        )
    assert "void it first" not in str(regenerate_refusal.value)
    # The named path works as written, with no credit note or
    # refund alongside it counting the -5.50 a second time.
    seed_movement(conn, lot_id, "receive", 100, "2026-02-01")
    february = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-02-01", period_end="2026-02-28"
    )
    assert february["total_cents"] == 5500
    billing_invoices.add_adjustment(
        conn,
        february["number"],
        amount_cents=-550,
        description="Settlement 2026-02-01 for INV-2026-0001",
    )
    settled = billing_invoices.add_adjustment(
        conn,
        february["number"],
        amount_cents=275,
        description="Settlement 2026-02-01 for INV-2026-0001",
    )
    assert settled["total_cents"] == 5225
    assert [line["amount_cents"] for line in settled["lines"] if line["kind"] == "adjustment"] == [
        -550,
        275,
    ]
    billing_invoices.issue_invoice(conn, february["number"], issued_at="2026-02-28")
    old = billing_invoices.get_invoice(conn, january["number"])
    assert old["status"] == "paid"
    assert old["total_cents"] == 5500
    assert old["paid_cents"] == 5500
    revenue = billing_reports.revenue_summary(conn, from_month="2026-01", to_month="2026-02")
    by_month: dict[str, int] = {}
    for row in revenue["rows"]:
        by_month[row["month"]] = by_month.get(row["month"], 0) + row["amount_cents"]
    assert by_month == {"2026-01": 5500, "2026-02": 5225}


def test_void_in_closed_month_needs_confirmation(conn: sqlite3.Connection) -> None:
    # Hand figures: the January invoice is 293.00 + 29.30 tax =
    # 322.30, issued 1 Feb. The desk day is 31 Dec 2026, so a void
    # dated 15 Nov 2026 lands in closed November 2026.
    invoice = january_invoice(conn)
    assert invoice["total_cents"] == 32230
    billing_invoices.issue_invoice(conn, invoice["number"], issued_at="2026-02-01")
    with pytest.raises(
        ValidationError,
        match=r"record the void in November 2026 \(2026-11\).*nothing was recorded.*--yes",
    ):
        billing_invoices.void_invoice(conn, invoice["number"], voided_at="2026-11-15")
    unchanged = billing_invoices.get_invoice(conn, invoice["number"])
    assert unchanged["status"] == "issued"
    assert unchanged["total_cents"] == 32230
    assert unchanged["paid_cents"] == 0
    assert not unchanged["voided_at"]
    void_audits = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE action = 'invoice.void' AND entity_id = ?",
        (invoice["number"],),
    ).fetchone()[0]
    assert void_audits == 0

    voided = billing_invoices.void_invoice(
        conn, invoice["number"], voided_at="2026-11-15", confirm=True
    )
    assert voided["status"] == "void"
    assert voided["voided_at"] == "2026-11-15T00:00:00Z"
    # February keeps +293.00/+29.30; November takes the reversal.
    february = billing_reports.revenue_summary(conn, from_month="2026-02", to_month="2026-02")
    assert february["total_cents"] == 29300
    assert february["tax_cents"] == 2930
    november = billing_reports.revenue_summary(conn, from_month="2026-11", to_month="2026-11")
    assert november["total_cents"] == -29300
    assert november["tax_cents"] == -2930


def test_void_draft_then_regenerate_same_period(conn: sqlite3.Connection) -> None:
    invoice = january_invoice(conn)
    voided = billing_invoices.void_invoice(conn, invoice["number"])
    assert voided["status"] == "void"
    with pytest.raises(StateError, match="already void"):
        billing_invoices.void_invoice(conn, invoice["number"])
    regenerated = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert regenerated["number"] == "INV-2026-0002"


# -- payments --------------------------------------------------------


def test_partial_then_full_payment(conn: sqlite3.Connection) -> None:
    invoice = january_invoice(conn)
    with pytest.raises(StateError, match="issued or overdue"):
        billing_invoices.record_payment(conn, invoice["number"], amount_cents=100)
    billing_invoices.issue_invoice(conn, invoice["number"], issued_at="2026-02-01")
    first = billing_invoices.record_payment(
        conn,
        invoice["number"],
        amount_cents=10000,
        method="card",
        reference="TXN-9",
        received_at="2026-02-10",
    )
    assert first["invoice_status"] == "issued"
    assert first["balance_cents"] == 22230
    second = billing_invoices.record_payment(
        conn, invoice["number"], amount_cents=22230, received_at="2026-02-20"
    )
    assert second["invoice_status"] == "paid"
    assert second["balance_cents"] == 0
    payments = billing_invoices.list_payments(conn, customer_code="ACME")
    assert [p["amount_cents"] for p in payments] == [22230, 10000]
    assert payments[1]["reference"] == "TXN-9"


def test_overpayment_rejected_with_balance(conn: sqlite3.Connection) -> None:
    invoice = january_invoice(conn)
    billing_invoices.issue_invoice(conn, invoice["number"], issued_at="2026-02-01")
    with pytest.raises(ValidationError, match=r"exceeds the balance of USD 322\.30"):
        billing_invoices.record_payment(
            conn, invoice["number"], amount_cents=invoice["total_cents"] + 1
        )
    with pytest.raises(ValidationError, match="payment amount"):
        billing_invoices.record_payment(conn, invoice["number"], amount_cents=0)
    with pytest.raises(ValidationError, match="payment method"):
        billing_invoices.record_payment(conn, invoice["number"], amount_cents=100, method="barter")


# -- overdue, balance, aging, revenue --------------------------------


# -- overdue, balance, aging, revenue --------------------------------


def test_overdue_view_and_sweep(conn: sqlite3.Connection) -> None:
    late = issued_invoice(conn, "LATE", due="2026-02-01")
    issued_invoice(conn, "FINE", due="2026-04-01")
    overdue = billing_reports.overdue_invoices(conn, as_of="2026-03-01")
    assert [row["number"] for row in overdue] == [late]
    assert overdue[0]["days_overdue"] == 28
    sweep = billing_reports.mark_overdue(conn, as_of="2026-03-01")
    assert sweep == {"as_of": "2026-03-01", "marked": 1, "numbers": [late]}
    assert billing_invoices.get_invoice(conn, late)["status"] == "overdue"
    assert billing_reports.mark_overdue(conn, as_of="2026-03-01")["marked"] == 0
    # Paying an overdue invoice in full settles it.
    payment = billing_invoices.record_payment(conn, late, amount_cents=10000)
    assert payment["invoice_status"] == "paid"


def test_customer_balance_and_credit_limit(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, "ACME", credit_limit_cents=15000)
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, total_cents, paid_cents, "
        "created_at) VALUES (?, 'INV-2026-0001', 'issued', 20000, 5000, ?), "
        "(?, 'INV-2026-0002', 'overdue', 3000, 0, ?), "
        "(?, 'INV-2026-0003', 'draft', 7000, 0, ?), "
        "(?, 'INV-2026-0004', 'paid', 9000, 9000, ?)",
        (customer_id, NOW, customer_id, NOW, customer_id, NOW, customer_id, NOW),
    )
    conn.commit()
    balance = billing_reports.customer_balance(conn, "ACME")
    assert balance["open_balance_cents"] == 18000
    assert balance["overdue_balance_cents"] == 3000
    assert balance["draft_total_cents"] == 7000
    assert balance["open_invoices"] == 2
    assert balance["over_credit_limit"] is True
    assert [b["customer_code"] for b in billing_reports.balances(conn)] == ["ACME"]


def test_balance_overdue_before_sweep_marks_it(conn: sqlite3.Connection) -> None:
    # Past due by date but still stored as issued: the morning
    # balance must show it overdue before the nightly sweep runs,
    # and the same after. A not-yet-due invoice stays out.
    issued_invoice(conn, "LATE", due="2020-01-01", total=10000, paid=2500)
    issued_invoice(conn, "FINE", due="2999-01-01", total=4000)
    assert billing_reports.customer_balance(conn, "LATE")["overdue_balance_cents"] == 7500
    assert billing_reports.customer_balance(conn, "FINE")["overdue_balance_cents"] == 0
    billing_reports.mark_overdue(conn, as_of="2020-01-02")
    assert billing_reports.customer_balance(conn, "LATE")["overdue_balance_cents"] == 7500


def test_aging_buckets(conn: sqlite3.Connection) -> None:
    issued_invoice(conn, "CURR", due="2026-03-15", total=1000)
    issued_invoice(conn, "D15", due="2026-02-14", total=2000)  # 15 days at Mar 1
    issued_invoice(conn, "D45", due="2026-01-15", total=3000)  # 45 days
    issued_invoice(conn, "D75", due="2025-12-16", total=4000)  # 75 days
    issued_invoice(conn, "D120", due="2025-11-01", total=5000, paid=1000)
    report = billing_reports.aging_report(conn, as_of="2026-03-01")
    assert report["totals"]["current"] == 1000
    assert report["totals"]["days_1_30"] == 2000
    assert report["totals"]["days_31_60"] == 3000
    assert report["totals"]["days_61_90"] == 4000
    assert report["totals"]["days_90_plus"] == 4000
    assert report["totals"]["total_cents"] == 14000
    by_code = {row["customer_code"]: row for row in report["customers"]}
    assert by_code["D120"]["total_cents"] == 4000


def test_revenue_summary_excludes_drafts_and_voids(conn: sqlite3.Connection) -> None:
    invoice = january_invoice(conn)
    billing_invoices.issue_invoice(conn, invoice["number"], issued_at="2026-02-01")
    draft = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-02-01", period_end="2026-02-28"
    )
    assert draft["status"] == "draft"
    summary = billing_reports.revenue_summary(conn)
    assert summary["total_cents"] == 29300
    assert summary["tax_cents"] == 2930
    assert summary["by_kind"]["storage"] == 22600
    assert {row["month"] for row in summary["rows"]} == {"2026-02"}
    february = billing_reports.revenue_summary(conn, from_month="2026-02", to_month="2026-02")
    assert february["total_cents"] == 29300
    march = billing_reports.revenue_summary(conn, from_month="2026-03")
    assert march["total_cents"] == 0
    with pytest.raises(ValidationError, match="month like"):
        billing_reports.revenue_summary(conn, from_month="2026-13")
    with pytest.raises(ValidationError, match="after to month"):
        billing_reports.revenue_summary(conn, from_month="2026-03", to_month="2026-02")


def test_list_invoices_filters(conn: sqlite3.Connection) -> None:
    invoice = january_invoice(conn)
    billing_invoices.issue_invoice(conn, invoice["number"], issued_at="2026-02-01")
    assert len(billing_invoices.list_invoices(conn, status="issued")) == 1
    assert len(billing_invoices.list_invoices(conn, status="draft")) == 0
    assert len(billing_invoices.list_invoices(conn, customer_code="acme")) == 1
    with pytest.raises(ValidationError, match="invoice status"):
        billing_invoices.list_invoices(conn, status="pending")
    with pytest.raises(NotFoundError):
        billing_invoices.get_invoice(conn, "INV-2026-9999")
