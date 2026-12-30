"""Shortfall tax kind and credit-note currency snapshots.

Two billing-completeness gaps: contract shortfall lines priced tax
only through the jurisdiction ``all`` rule (or the rate-card
fallback) because ``shortfall`` was not a tax charge kind, and a
credit note against a foreign-currency invoice carried no record of
the currency or FX rate it reversed.
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from frostline import (
    billing,
    billing_extras,
    billing_extras_statements,
    billing_invoices,
    currency,
    tax,
)
from frostline.billing_completeness_schema import (
    apply_billing_completeness_schema,
    billing_completeness_present,
)
from frostline.currency_schema import apply_currency_schema
from frostline.errors import StateError
from frostline.tax_schema import apply_tax_schema
from helpers import seed_customer

NOW = "2026-01-01T00:00:00Z"


def seed_activity(conn: sqlite3.Connection) -> None:
    """100 units received Jan 1; Jan 1-10 prices 15000 + 1500 tax."""
    customer_id = seed_customer(conn, "ACME", now=NOW)
    cursor = conn.execute(
        "INSERT INTO products (customer_id, sku, name, created_at) VALUES (?, 'PEAS', 'Peas', ?)",
        (customer_id, NOW),
    )
    product_id = int(cursor.lastrowid or 0)
    cursor = conn.execute(
        "INSERT INTO lots (product_id, lot_code, created_at) VALUES (?, 'L1', ?)",
        (product_id, NOW),
    )
    lot_id = int(cursor.lastrowid or 0)
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
        "VALUES ('receive', ?, 100, '2026-01-01T08:00:00Z')",
        (lot_id,),
    )
    conn.commit()
    billing.create_rate_card(
        conn,
        name="Standard 2026",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        min_charge_cents=0,
        tax_rate_bps=1000,
    )


def customer_id(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()
    return int(row["id"])


# -- shortfall as a tax charge kind -----------------------------------


def test_shortfall_is_a_charge_kind(conn: sqlite3.Connection) -> None:
    assert "shortfall" in tax.CHARGE_KINDS
    assert "shortfall" in tax.RULE_KINDS


def test_shortfall_rule_prices_shortfall_lines(conn: sqlite3.Connection) -> None:
    apply_tax_schema(conn)
    seed_activity(conn)
    tax.create_jurisdiction(conn, code="CA-ON", name="Ontario, Canada")
    tax.set_profile(conn, customer_code="ACME", jurisdiction_code="CA-ON")
    tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="all",
        rate_bps=1300,
        valid_from="2026-01-01",
    )
    tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="shortfall",
        rate_bps=500,
        valid_from="2026-01-01",
    )
    computed = tax.compute_tax(
        conn,
        customer_id=customer_id(conn),
        lines=[
            {"kind": "storage", "amount_cents": 10000},
            {"kind": "shortfall", "amount_cents": 20000},
        ],
        on_date=date(2026, 1, 31),
        fallback_bps=1000,
    )
    assert computed is not None
    by_kind = {entry["charge_kind"]: entry for entry in computed["breakdown"]}
    # Storage takes the all rule; shortfall takes its own kind rule.
    assert by_kind["storage"]["rate_bps"] == 1300
    assert by_kind["storage"]["source"] == "all_rule"
    assert by_kind["shortfall"]["rate_bps"] == 500
    assert by_kind["shortfall"]["source"] == "rule"
    assert by_kind["shortfall"]["tax_cents"] == 1000
    assert computed["tax_cents"] == 1300 + 1000


def test_shortfall_without_rule_uses_all_then_card(conn: sqlite3.Connection) -> None:
    apply_tax_schema(conn)
    seed_activity(conn)
    tax.create_jurisdiction(conn, code="CA-ON", name="Ontario, Canada")
    tax.set_profile(conn, customer_code="ACME", jurisdiction_code="CA-ON")
    lines = [{"kind": "shortfall", "amount_cents": 20000}]
    computed = tax.compute_tax(
        conn,
        customer_id=customer_id(conn),
        lines=lines,
        on_date=date(2026, 1, 31),
        fallback_bps=1000,
    )
    assert computed is not None
    entry = computed["breakdown"][0]
    assert entry["source"] == "rate_card"
    assert entry["tax_cents"] == 2000
    tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="all",
        rate_bps=1300,
        valid_from="2026-01-01",
    )
    computed = tax.compute_tax(
        conn,
        customer_id=customer_id(conn),
        lines=lines,
        on_date=date(2026, 1, 31),
        fallback_bps=1000,
    )
    assert computed is not None
    entry = computed["breakdown"][0]
    assert entry["source"] == "all_rule"
    assert entry["tax_cents"] == 2600


def test_completeness_migration_admits_shortfall_on_old_tax_rules(
    conn: sqlite3.Connection,
) -> None:
    """A database whose tax_rules CHECK predates shortfall is rebuilt."""
    apply_tax_schema(conn)
    seed_activity(conn)
    tax.create_jurisdiction(conn, code="CA-ON", name="Ontario, Canada")
    tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=1300,
        valid_from="2026-01-01",
    )
    # Simulate the pre-shortfall CHECK by rebuilding the table the
    # way the original tax migration created it.
    conn.executescript(
        """
        PRAGMA foreign_keys = OFF;
        BEGIN;
        CREATE TABLE tax_rules_old (
            id INTEGER PRIMARY KEY,
            jurisdiction_id INTEGER NOT NULL REFERENCES tax_jurisdictions(id),
            charge_kind TEXT NOT NULL CHECK (charge_kind IN (
                'all', 'storage', 'receiving', 'picking', 'shipping',
                'minimum', 'adjustment', 'tempering', 'detention')),
            rate_bps INTEGER NOT NULL CHECK (rate_bps >= 0 AND rate_bps <= 10000),
            valid_from TEXT NOT NULL,
            valid_to TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            retired_at TEXT NOT NULL DEFAULT '',
            CHECK (valid_to = '' OR valid_to >= valid_from),
            CHECK (status <> 'retired' OR retired_at <> '')
        );
        INSERT INTO tax_rules_old SELECT * FROM tax_rules;
        DROP TABLE tax_rules;
        ALTER TABLE tax_rules_old RENAME TO tax_rules;
        CREATE INDEX idx_tax_rules_jurisdiction
            ON tax_rules(jurisdiction_id, charge_kind, status, valid_from);
        COMMIT;
        PRAGMA foreign_keys = ON;
        """
    )
    assert not billing_completeness_present(conn)
    apply_billing_completeness_schema(conn)
    apply_billing_completeness_schema(conn)  # idempotent
    assert billing_completeness_present(conn)
    # The pre-existing rule survived the rebuild with its id.
    rules = tax.list_rules(conn, jurisdiction_code="CA-ON")
    assert [(rule["charge_kind"], rule["rate_bps"]) for rule in rules] == [("storage", 1300)]
    created = tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="shortfall",
        rate_bps=500,
        valid_from="2026-01-01",
    )
    assert created["charge_kind"] == "shortfall"


# -- credit-note currency snapshot ------------------------------------


def eur_invoice(conn: sqlite3.Connection) -> dict:
    """Issued EUR invoice: 16500 EUR cents, snapshotted at 1.08."""
    apply_currency_schema(conn)
    seed_activity(conn)
    currency.create_currency(conn, code="USD", name="US dollar", is_base=True)
    currency.create_currency(conn, code="EUR", name="Euro")
    currency.create_fx_rate(
        conn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=108,
        rate_denominator=100,
        valid_from="2026-01-01",
        valid_to="2026-01-31",
        source="test",
    )
    card = billing.list_rate_cards(conn)[0]
    currency.assign_rate_card_currency(conn, rate_card_id=int(card["id"]), currency_code="EUR")
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    return billing_invoices.issue_invoice(conn, invoice["number"], issued_at="2026-01-11T09:00:00Z")


def test_credit_note_snapshots_invoice_currency_and_fx(
    conn: sqlite3.Connection,
) -> None:
    issued = eur_invoice(conn)
    apply_billing_completeness_schema(conn)
    note = billing_extras.issue_credit_note(
        conn,
        issued["number"],
        reason="Damaged cases",
        amount_cents=5000,
        issued_at="2026-02-15T09:00:00Z",
    )
    snapshot = note["currency"]
    assert snapshot is not None
    assert snapshot["currency_code"] == "EUR"
    assert snapshot["base_currency_code"] == "USD"
    # The rate the invoice itself snapshotted (108/100 reduced), even
    # though that FX window had closed before the credit was issued:
    # a credit reverses the original charge at its original rate.
    assert snapshot["fx_rate_numerator"] == 27
    assert snapshot["fx_rate_denominator"] == 25
    assert snapshot["amount_base_cents"] == 5400
    assert snapshot["snapshotted_at"] != ""
    # Reads and listings show the same snapshot.
    fetched = billing_extras.get_credit_note(conn, note["number"])
    assert fetched["currency"]["amount_base_cents"] == 5400
    listed = billing_extras.list_credit_notes(conn, customer_code="ACME")
    assert listed[0]["currency"]["currency_code"] == "EUR"


def test_credit_note_without_invoice_currency_has_no_snapshot(
    conn: sqlite3.Connection,
) -> None:
    seed_activity(conn)
    apply_billing_completeness_schema(conn)
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    issued = billing_invoices.issue_invoice(
        conn, invoice["number"], issued_at="2026-01-11T09:00:00Z"
    )
    note = billing_extras.issue_credit_note(
        conn, issued["number"], reason="Goodwill", amount_cents=1000
    )
    assert note["currency"] is None


def test_credit_note_before_completeness_migration_is_legacy(
    conn: sqlite3.Connection,
) -> None:
    """Without the snapshot table, issuing works exactly as before."""
    issued = eur_invoice(conn)
    conn.execute("DROP TABLE credit_note_currencies")
    assert not billing_completeness_present(conn)
    note = billing_extras.issue_credit_note(
        conn, issued["number"], reason="Damaged cases", amount_cents=5000
    )
    assert note["currency"] is None
    assert note["amount_cents"] == 5000


def test_credit_note_snapshot_resolves_fx_when_invoice_unsnapshotted(
    conn: sqlite3.Connection,
) -> None:
    """An invoice currency row with no snapshot prices at credit issue."""
    issued = eur_invoice(conn)
    apply_billing_completeness_schema(conn)
    conn.execute(
        "UPDATE invoice_currencies SET fx_rate_numerator = NULL, "
        "fx_rate_denominator = NULL, subtotal_base_cents = NULL, "
        "tax_base_cents = NULL, total_base_cents = NULL, snapshotted_at = ''"
    )
    conn.commit()
    note = billing_extras.issue_credit_note(
        conn,
        issued["number"],
        reason="Damaged cases",
        amount_cents=5000,
        issued_at="2026-01-20T09:00:00Z",
    )
    assert note["currency"]["amount_base_cents"] == 5400


def test_credit_note_refused_when_no_fx_can_price_it(
    conn: sqlite3.Connection,
) -> None:
    issued = eur_invoice(conn)
    apply_billing_completeness_schema(conn)
    conn.execute(
        "UPDATE invoice_currencies SET fx_rate_numerator = NULL, "
        "fx_rate_denominator = NULL, subtotal_base_cents = NULL, "
        "tax_base_cents = NULL, total_base_cents = NULL, snapshotted_at = ''"
    )
    conn.commit()
    with pytest.raises(StateError):
        billing_extras.issue_credit_note(
            conn,
            issued["number"],
            reason="Damaged cases",
            amount_cents=5000,
            issued_at="2026-03-15T09:00:00Z",
        )
    # The refused issue rolled back: no note was left behind.
    assert billing_extras.list_credit_notes(conn, customer_code="ACME") == []


def test_statement_credit_entry_shows_snapshot(conn: sqlite3.Connection) -> None:
    issued = eur_invoice(conn)
    apply_billing_completeness_schema(conn)
    billing_extras.issue_credit_note(
        conn,
        issued["number"],
        reason="Damaged cases",
        amount_cents=5000,
        issued_at="2026-02-15T09:00:00Z",
    )
    statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-02-01", period_end="2026-02-28"
    )
    entries = [e for e in statement["entries"] if e["kind"] == "credit_note"]
    assert len(entries) == 1
    assert entries[0]["currency_code"] == "EUR"
    assert entries[0]["base_currency_code"] == "USD"
    assert entries[0]["amount_base_cents"] == -5400
