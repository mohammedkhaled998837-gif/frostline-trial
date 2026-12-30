"""Billing services: invoice lifecycle, payments, and reports.

Rate cards, accrual, and previews live in ``test_billing``;
shared seeds in ``billing_helpers``.
"""

from __future__ import annotations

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
    with pytest.raises(StateError, match="only draft"):
        billing_invoices.add_adjustment(
            conn, invoice["number"], amount_cents=100, description="Late fee"
        )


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
        conn, invoice["number"], amount_cents=-6000, description="Qty correction"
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
        conn, invoice["number"], amount_cents=-5000, description="Qty correction"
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
    with pytest.raises(StateError, match="refund them before voiding"):
        billing_invoices.void_invoice(conn, invoice["number"])
    billing_invoices.record_payment(
        conn, invoice["number"], amount_cents=invoice["total_cents"] - 1000
    )
    with pytest.raises(StateError, match="is paid"):
        billing_invoices.void_invoice(conn, invoice["number"])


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
