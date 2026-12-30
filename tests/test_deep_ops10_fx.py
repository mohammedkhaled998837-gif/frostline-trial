"""Deep boundary tests: credit-note FX rounding.

Split from test_deep_ops10.py at the domain seam; pins rounding ties,
zero-minor-unit currencies, inverse rates, and snapshot immutability.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from frostline import billing, billing_extras, billing_extras_statements, billing_invoices, currency
from frostline.billing_completeness_schema import apply_billing_completeness_schema
from frostline.currency_schema import apply_currency_schema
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


def foreign_invoice(
    conn: sqlite3.Connection,
    *,
    code: str = "EUR",
    name: str = "Euro",
    minor_units: int = 2,
    rate: tuple[int, int] = (108, 100),
    inverse_only: bool = False,
) -> dict[str, Any]:
    """Issued invoice in ``code`` against a USD base, completeness on."""
    apply_currency_schema(conn)
    seed_activity(conn)
    currency.create_currency(conn, code="USD", name="US dollar", is_base=True)
    if code != "USD":
        currency.create_currency(conn, code=code, name=name, minor_units=minor_units)
        from_code, to_code = ("USD", code) if inverse_only else (code, "USD")
        currency.create_fx_rate(
            conn,
            from_code=from_code,
            to_code=to_code,
            rate_numerator=rate[0],
            rate_denominator=rate[1],
            valid_from="2026-01-01",
            valid_to="2026-01-31",
            source="test",
        )
    card = billing.list_rate_cards(conn)[0]
    currency.assign_rate_card_currency(conn, rate_card_id=int(card["id"]), currency_code=code)
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    issued = billing_invoices.issue_invoice(
        conn, invoice["number"], issued_at="2026-01-11T09:00:00Z"
    )
    apply_billing_completeness_schema(conn)
    return issued


def credit(conn: sqlite3.Connection, invoice: dict[str, Any], amount: int) -> dict[str, Any]:
    return billing_extras.issue_credit_note(
        conn,
        invoice["number"],
        reason="Boundary credit",
        amount_cents=amount,
        issued_at="2026-02-15T09:00:00Z",
    )


@pytest.mark.parametrize(
    ("amount", "expected_base"),
    [(1, 1), (2, 1), (3, 2), (4, 2), (5, 3), (7, 4)],
)
def test_credit_fx_half_up_ties_at_one_half(
    conn: sqlite3.Connection, amount: int, expected_base: int
) -> None:
    invoice = foreign_invoice(conn, rate=(50, 100))
    note = credit(conn, invoice, amount)
    # Rate reduces to 1/2; odd amounts land on exact half cents and
    # round away from zero, once.
    assert note["currency"]["fx_rate_numerator"] == 1
    assert note["currency"]["fx_rate_denominator"] == 2
    assert note["currency"]["amount_base_cents"] == expected_base


@pytest.mark.parametrize(
    ("amount", "expected_base"),
    [(1, 1), (6, 6), (12, 13), (25, 27), (100, 108), (463, 500)],
)
def test_credit_fx_rounding_at_27_over_25(
    conn: sqlite3.Connection, amount: int, expected_base: int
) -> None:
    invoice = foreign_invoice(conn)
    note = credit(conn, invoice, amount)
    assert note["currency"]["amount_base_cents"] == expected_base


def test_credit_fx_zero_minor_unit_currency(conn: sqlite3.Connection) -> None:
    # JPY has no minor unit: 150 yen at 1/150 USD is exactly $1.00,
    # and single yen still convert through the exponent shift.
    invoice = foreign_invoice(conn, code="JPY", name="Japanese yen", minor_units=0, rate=(1, 150))
    assert credit(conn, invoice, 150)["currency"]["amount_base_cents"] == 100
    assert credit(conn, invoice, 1)["currency"]["amount_base_cents"] == 1
    assert credit(conn, invoice, 3)["currency"]["amount_base_cents"] == 2
    assert credit(conn, invoice, 75)["currency"]["amount_base_cents"] == 50


def test_credit_fx_base_currency_invoice_snapshots_identity(
    conn: sqlite3.Connection,
) -> None:
    invoice = foreign_invoice(conn, code="USD", name="US dollar")
    note = credit(conn, invoice, 1234)
    snapshot = note["currency"]
    assert snapshot["currency_code"] == "USD"
    assert snapshot["base_currency_code"] == "USD"
    assert (snapshot["fx_rate_numerator"], snapshot["fx_rate_denominator"]) == (1, 1)
    assert snapshot["amount_base_cents"] == 1234


def test_credit_fx_inverse_rate_reciprocates_exactly(conn: sqlite3.Connection) -> None:
    # Only USD->EUR is priced; the EUR invoice and its credit must
    # convert at the exact reciprocal, not a rounded decimal.
    invoice = foreign_invoice(conn, rate=(25, 27), inverse_only=True)
    note = credit(conn, invoice, 2500)
    assert note["currency"]["fx_rate_numerator"] == 27
    assert note["currency"]["fx_rate_denominator"] == 25
    assert note["currency"]["amount_base_cents"] == 2700


def test_credit_snapshot_immutable_and_audited(conn: sqlite3.Connection) -> None:
    invoice = foreign_invoice(conn)
    note = credit(conn, invoice, 5000)
    assert note["currency"]["amount_base_cents"] == 5400
    # A later, different FX rate never restates the frozen snapshot.
    currency.create_fx_rate(
        conn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=200,
        rate_denominator=100,
        valid_from="2026-02-01",
        source="test",
    )
    fetched = billing_extras.get_credit_note(conn, note["number"])
    assert fetched["currency"]["amount_base_cents"] == 5400
    assert fetched["currency"]["fx_rate_numerator"] == 27
    audit = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'credit_note.issue'"
    ).fetchone()
    detail = json.loads(str(audit["detail"]))
    assert detail["amount_base_cents"] == 5400
    assert detail["currency_code"] == "EUR"


def test_multiple_credits_statement_base_sum(conn: sqlite3.Connection) -> None:
    invoice = foreign_invoice(conn)
    credit(conn, invoice, 5000)
    credit(conn, invoice, 2500)
    statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-02-01", period_end="2026-02-28"
    )
    entries = [e for e in statement["entries"] if e["kind"] == "credit_note"]
    assert sorted(e["amount_base_cents"] for e in entries) == [-5400, -2700]
    assert sum(e["amount_base_cents"] for e in entries) == -8100
    listed = billing_extras.list_credit_notes(conn, customer_code="ACME")
    assert sum(n["currency"]["amount_base_cents"] for n in listed) == 8100
