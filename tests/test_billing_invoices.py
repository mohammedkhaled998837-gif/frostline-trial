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
