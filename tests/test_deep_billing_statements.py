"""Deep edge-case tests for statements, proration, and billing runs.

Split from test_deep_billing.py at the statements seam; credit-note
and dunning edges stay there.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import (
    billing,
    billing_extras,
    billing_extras_apply,
    billing_extras_runs,
    billing_extras_statements,
    billing_invoices,
    billing_reports,
)
from frostline.errors import NotFoundError, StateError, ValidationError
from helpers import seed_customer, seed_lot, seed_product
from test_billing_extras import seed_invoice
from test_deep_billing import NOW, issue

# -- statements ---------------------------------------------------------------


def test_statement_opening_balance_and_same_day_order(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(
        conn,
        customer_id,
        "INV-DEC",
        total_cents=10000,
        issued_at="2025-12-05T09:00:00Z",
        due_at="2026-01-04",
        lines=[("Storage", 10000)],
    )
    seed_invoice(
        conn,
        customer_id,
        "INV-JAN",
        total_cents=8000,
        issued_at="2026-01-10T09:00:00Z",
        due_at="2026-02-09",
        lines=[("Storage", 8000)],
    )
    invoice_id = int(
        conn.execute("SELECT id FROM invoices WHERE number = 'INV-JAN'").fetchone()["id"]
    )
    conn.execute(
        "INSERT INTO payments (invoice_id, amount_cents, method, received_at, created_at) "
        "VALUES (?, 8000, 'bank', '2026-01-10T15:00:00Z', ?)",
        (invoice_id, NOW),
    )
    conn.commit()
    statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert statement["opening_balance_cents"] == 10000
    # Same day: the invoice lands before its payment, so the running
    # balance never dips below the opening balance on paper.
    assert [entry["kind"] for entry in statement["entries"]] == ["invoice", "payment"]
    assert [entry["running_balance_cents"] for entry in statement["entries"]] == [18000, 10000]
    assert statement["closing_balance_cents"] == 10000


def test_statement_excludes_drafts_voids_and_outside_period(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(conn, customer_id, "INV-DRAFT", status="draft", total_cents=5000)
    seed_invoice(
        conn,
        customer_id,
        "INV-VOID",
        status="void",
        total_cents=5000,
        issued_at="2026-01-10T09:00:00Z",
        lines=[("Storage", 5000)],
    )
    seed_invoice(
        conn,
        customer_id,
        "INV-FEB",
        total_cents=5000,
        issued_at="2026-02-01T09:00:00Z",
        due_at="2026-03-03",
        lines=[("Storage", 5000)],
    )
    statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert statement["entries"] == []
    assert statement["closing_balance_cents"] == 0


def test_statement_unapplied_credit_as_of_period_end(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(
        conn,
        customer_id,
        total_cents=10000,
        issued_at="2026-01-05T09:00:00Z",
        lines=[("Storage", 10000)],
    )
    issue(conn, 4000, issued_at="2026-01-20")
    january = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert january["unapplied_credit_cents"] == 4000
    assert january["net_owed_cents"] == 6000
    # A period ending before the note was issued sees no credit.
    early = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-01-01", period_end="2026-01-19"
    )
    assert early["unapplied_credit_cents"] == 0
    assert early["net_owed_cents"] == 10000


def test_statement_and_revenue_keep_void_in_its_own_period(
    conn: sqlite3.Connection,
) -> None:
    # Hand numbers: March invoices 1000 + 500 = 1500. In April a
    # 200 credit corrects the first to 800 and the 500 invoice is
    # voided, so April moves -200 and -500 and closes at 800, with
    # April opening equal to March closing. March is not restated.
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(
        conn,
        customer_id,
        "INV-MAR-A",
        total_cents=100000,
        issued_at="2026-03-31T09:00:00Z",
        due_at="2026-04-30",
        lines=[("Storage March", 100000)],
    )
    seed_invoice(
        conn,
        customer_id,
        "INV-MAR-B",
        total_cents=50000,
        issued_at="2026-03-31T09:00:00Z",
        due_at="2026-04-30",
        lines=[("Handling March", 50000)],
    )
    note = billing_extras.issue_credit_note(
        conn,
        "INV-MAR-A",
        reason="March correction",
        amount_cents=20000,
        issued_at="2026-04-15",
    )
    billing_extras_apply.apply_credit(
        conn, note["number"], "INV-MAR-A", amount_cents=20000, applied_at="2026-04-15"
    )
    voided = billing_invoices.void_invoice(conn, "INV-MAR-B", voided_at="2026-04-15", confirm=True)
    assert voided["voided_at"] == "2026-04-15T00:00:00Z"

    march = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-03-01", period_end="2026-03-31"
    )
    assert march["opening_balance_cents"] == 0
    assert march["invoiced_cents"] == 150000
    assert march["closing_balance_cents"] == 150000
    april = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-04-01", period_end="2026-04-30"
    )
    assert april["opening_balance_cents"] == march["closing_balance_cents"]
    assert april["closing_balance_cents"] == 80000
    assert april["net_owed_cents"] == 80000
    assert sum(e["balance_effect_cents"] for e in april["entries"]) == -70000
    void_entries = [e for e in april["entries"] if e["kind"] == "invoice_void"]
    assert [(e["date"], e["reference"], e["amount_cents"]) for e in void_entries] == [
        ("2026-04-15", "INV-MAR-B", -50000)
    ]
    may = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-05-01", period_end="2026-05-31"
    )
    assert may["opening_balance_cents"] == april["closing_balance_cents"]

    revenue = billing_reports.revenue_summary(conn, from_month="2026-03", to_month="2026-04")
    # April also carries the 200.00 credit note as its own line.
    assert {(row["month"], row["kind"], row["amount_cents"]) for row in revenue["rows"]} == {
        ("2026-03", "storage", 150000),
        ("2026-04", "storage", -50000),
        ("2026-04", "credit_note", -20000),
    }
    assert billing_reports.customer_balance(conn, "ACME")["open_balance_cents"] == 80000
    with pytest.raises(ValidationError, match="before it existed"):
        billing_invoices.void_invoice(conn, "INV-MAR-A", voided_at="2026-03-30")


def test_statement_period_validation_and_single_day(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(
        conn,
        customer_id,
        total_cents=7000,
        issued_at="2026-01-15T09:00:00Z",
        lines=[("Storage", 7000)],
    )
    statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-01-15", period_end="2026-01-15"
    )
    assert statement["invoiced_cents"] == 7000
    with pytest.raises(ValidationError, match="before period start"):
        billing_extras_statements.customer_statement(
            conn, "ACME", period_start="2026-01-31", period_end="2026-01-01"
        )
    with pytest.raises(NotFoundError):
        billing_extras_statements.customer_statement(
            conn, "NOPE", period_start="2026-01-01", period_end="2026-01-31"
        )


def test_statement_text_rendering_truncates_and_closes(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(
        conn,
        customer_id,
        total_cents=10000,
        issued_at="2026-01-05T09:00:00Z",
        lines=[("Storage", 10000)],
    )
    issue(conn, 2500, issued_at="2026-01-20")
    statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    text = billing_extras_statements.render_statement_text(statement)
    assert "Statement for" in text
    assert "Opening balance" in text
    assert "Closing balance" in text
    assert "Less unapplied credit" in text
    assert "Net amount owed" in text
    assert text.endswith("\n")
    # Without unapplied credit the net lines are omitted.
    statement["unapplied_credit_cents"] = 0
    plain = billing_extras_statements.render_statement_text(statement)
    assert "Less unapplied credit" not in plain


# -- proration and billing run --------------------------------------------------


def prorated_setup(conn: sqlite3.Connection) -> int:
    customer_id = seed_customer(conn, now=NOW)
    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "L1")
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
        "VALUES ('receive', ?, 100, '2026-01-01T08:00:00Z')",
        (lot_id,),
    )
    conn.commit()
    return customer_id


def rate_card(conn: sqlite3.Connection, name: str, **kwargs: object) -> dict:
    defaults: dict[str, object] = {
        "customer_code": "ACME",
        "effective_from": "2026-01-01",
        "storage_cents_per_unit_day": 10,
        "receiving_cents_per_unit": 50,
        "tax_rate_bps": 1000,
    }
    defaults.update(kwargs)
    return billing.create_rate_card(conn, name=name, **defaults)  # type: ignore[arg-type]


def prorated(conn: sqlite3.Connection) -> dict:
    return billing_extras_runs.preview_charges_prorated(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )


def test_proration_card_starting_on_last_day_gets_one_day_segment(
    conn: sqlite3.Connection,
) -> None:
    prorated_setup(conn)
    rate_card(conn, "Old")
    rate_card(conn, "New", effective_from="2026-01-31", storage_cents_per_unit_day=20)
    preview = prorated(conn)
    assert [(s["period_start"], s["period_end"]) for s in preview["segments"]] == [
        ("2026-01-01", "2026-01-30"),
        ("2026-01-31", "2026-01-31"),
    ]
    # 100 units: 30 days at 10c + 1 day at 20c, receiving at old card.
    storage = [line for line in preview["lines"] if line["kind"] == "storage"]
    assert [line["amount_cents"] for line in storage] == [30000, 2000]


def test_proration_effective_to_is_inclusive(conn: sqlite3.Connection) -> None:
    prorated_setup(conn)
    rate_card(conn, "Old", effective_to="2026-01-15")
    rate_card(conn, "New", effective_from="2026-01-01", storage_cents_per_unit_day=20)
    preview = prorated(conn)
    # Both cards exist from Jan 1; the later-created "New" would win
    # resolution outright, so instead verify the boundary mechanics
    # with a default card taking over after the customer card ends.
    assert preview["segments"]
    conn.execute("DELETE FROM rate_cards")
    conn.commit()
    rate_card(conn, "Customer old", effective_to="2026-01-15")
    billing.create_rate_card(
        conn,
        name="Site default",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=30,
        receiving_cents_per_unit=50,
        tax_rate_bps=1000,
    )
    preview = prorated(conn)
    assert [(s["period_start"], s["rate_card_name"]) for s in preview["segments"]] == [
        ("2026-01-01", "Customer old"),
        ("2026-01-16", "Site default"),
    ]


def test_proration_cards_outside_period_do_not_split(conn: sqlite3.Connection) -> None:
    prorated_setup(conn)
    rate_card(conn, "Current")
    rate_card(conn, "Future", effective_from="2026-02-01", storage_cents_per_unit_day=99)
    rate_card(
        conn,
        "Expired",
        effective_from="2025-01-01",
        effective_to="2025-12-31",
        storage_cents_per_unit_day=99,
    )
    preview = prorated(conn)
    assert preview["prorated"] is False
    assert len(preview["segments"]) == 1
    assert preview["segments"][0]["rate_card_name"] == "Current"


def test_proration_validation_and_missing_card(conn: sqlite3.Connection) -> None:
    prorated_setup(conn)
    with pytest.raises(ValidationError, match="before period start"):
        billing_extras_runs.preview_charges_prorated(
            conn, customer_code="ACME", period_start="2026-01-31", period_end="2026-01-01"
        )
    with pytest.raises(NotFoundError):
        billing_extras_runs.preview_charges_prorated(
            conn, customer_code="NOPE", period_start="2026-01-01", period_end="2026-01-31"
        )
    with pytest.raises(StateError):
        prorated(conn)  # no rate card at all


def test_billing_run_no_customers_and_dry_run_writes_nothing(
    conn: sqlite3.Connection,
) -> None:
    result = billing_extras_runs.billing_run(
        conn, period_start="2026-01-01", period_end="2026-01-31", dry_run=True
    )
    assert result["outcomes"] == []
    assert result["counts"] == {}
    prorated_setup(conn)
    rate_card(conn, "Rates")
    result = billing_extras_runs.billing_run(
        conn, period_start="2026-01-01", period_end="2026-01-31", dry_run=True
    )
    assert result["outcomes"][0]["outcome"] == "would_generate"
    assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 0
    assert (
        conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'billing.run'").fetchone()[0]
        == 0
    )


def test_billing_run_issue_and_error_isolation(conn: sqlite3.Connection) -> None:
    prorated_setup(conn)
    rate_card(conn, "Rates")
    # BETA has activity but no rate card: its error must not stop ACME.
    beta_id = seed_customer(conn, "BETA", now=NOW)
    beta_product = seed_product(conn, beta_id, "CORN")
    beta_lot = seed_lot(conn, beta_product, "L1")
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
        "VALUES ('receive', ?, 10, '2026-01-01T08:00:00Z')",
        (beta_lot,),
    )
    conn.commit()
    result = billing_extras_runs.billing_run(
        conn, period_start="2026-01-01", period_end="2026-01-31", issue=True
    )
    outcomes = {o["customer_code"]: o for o in result["outcomes"]}
    assert outcomes["ACME"]["outcome"] == "generated"
    assert outcomes["ACME"]["invoice_status"] == "issued"
    assert outcomes["BETA"]["outcome"] == "error"
    assert result["counts"] == {"generated": 1, "error": 1}


def test_billing_run_reversed_period_rejected(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="before period start"):
        billing_extras_runs.billing_run(conn, period_start="2026-01-31", period_end="2026-01-01")
