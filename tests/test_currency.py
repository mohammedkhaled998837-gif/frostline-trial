"""Service tests for currencies, FX rates, and invoice snapshots."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date

import pytest

from frostline import billing, billing_extras_runs, billing_invoices, currency, currency_reports
from frostline.currency_schema import apply_currency_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from helpers import seed_customer

NOW = "2026-01-01T00:00:00Z"


def seed_activity(conn: sqlite3.Connection, code: str = "ACME") -> int:
    """100 units received Jan 1; Jan 1-10 prices 15000 + 1500 tax."""
    customer_id = seed_customer(conn, code, now=NOW)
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
    return customer_id


def make_card(conn: sqlite3.Connection, **overrides: object) -> dict:
    params: dict = {
        "name": "Standard 2026",
        "effective_from": "2026-01-01",
        "storage_cents_per_unit_day": 10,
        "receiving_cents_per_unit": 50,
        "picking_cents_per_unit": 30,
        "shipping_cents_per_order": 500,
        "min_charge_cents": 0,
        "tax_rate_bps": 1000,
    }
    params.update(overrides)
    return billing.create_rate_card(conn, **params)


@pytest.fixture()
def cconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_currency_schema(conn)
    seed_activity(conn)
    make_card(conn)
    yield conn


def setup_eur(conn: sqlite3.Connection, *, rate: tuple[int, int] = (108, 100)) -> dict:
    currency.create_currency(conn, code="USD", name="US dollar", is_base=True)
    currency.create_currency(conn, code="EUR", name="Euro")
    currency.create_fx_rate(
        conn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=rate[0],
        rate_denominator=rate[1],
        valid_from="2026-01-01",
        source="test",
    )
    card = billing.list_rate_cards(conn)[0]
    currency.assign_rate_card_currency(conn, rate_card_id=int(card["id"]), currency_code="EUR")
    return card


def preview(conn: sqlite3.Connection) -> dict:
    return billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )


def test_currency_services_require_schema(conn: sqlite3.Connection) -> None:
    for table in (
        "invoice_currencies",
        "rate_card_currencies",
        "fx_rates",
        "currencies",
    ):
        conn.execute(f"DROP TABLE {table}")
    with pytest.raises(DatabaseError):
        currency.create_currency(conn, code="USD", name="US dollar")
    with pytest.raises(DatabaseError):
        currency_reports.revaluation_report(conn)


def test_preview_without_currency_tables_is_legacy(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    result = preview(conn)
    assert result["subtotal_cents"] == 15_000
    assert result["total_cents"] == 16_500
    assert result["currency_code"] is None
    assert result["total_base_cents"] is None
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    issued = billing_invoices.issue_invoice(
        conn, invoice["number"], issued_at="2026-01-11T09:00:00Z"
    )
    assert issued["currency"] is None
    assert issued["status"] == "issued"


def test_create_currency_validation(cconn: sqlite3.Connection) -> None:
    created = currency.create_currency(cconn, code="usd", name="US dollar", is_base=True)
    assert created["code"] == "USD"
    assert created["is_base"] is True
    with pytest.raises(ConflictError):
        currency.create_currency(cconn, code="USD", name="Again")
    with pytest.raises(ConflictError):
        currency.create_currency(cconn, code="EUR", name="Euro", is_base=True)
    with pytest.raises(ValidationError):
        currency.create_currency(cconn, code="EURO", name="Euro")
    with pytest.raises(ValidationError):
        currency.create_currency(cconn, code="JPY", name="Yen", minor_units=9)
    with pytest.raises(NotFoundError):
        currency.get_currency(cconn, "GBP")


def test_set_base_and_retire_guards(cconn: sqlite3.Connection) -> None:
    currency.create_currency(cconn, code="USD", name="US dollar", is_base=True)
    currency.create_currency(cconn, code="EUR", name="Euro")
    with pytest.raises(StateError):
        currency.retire_currency(cconn, "USD")
    moved = currency.set_base_currency(cconn, "EUR")
    assert moved["is_base"] is True
    assert currency.base_currency(cconn)["code"] == "EUR"  # type: ignore[index]
    retired = currency.retire_currency(cconn, "USD")
    assert retired["status"] == "retired"
    with pytest.raises(StateError):
        currency.set_base_currency(cconn, "USD")
    with pytest.raises(StateError):
        currency.create_fx_rate(
            cconn,
            from_code="USD",
            to_code="EUR",
            rate_numerator=92,
            rate_denominator=100,
            valid_from="2026-01-01",
        )


def test_fx_overlap_guard_and_retire_frees_window(cconn: sqlite3.Connection) -> None:
    currency.create_currency(cconn, code="USD", name="US dollar", is_base=True)
    currency.create_currency(cconn, code="EUR", name="Euro")
    first = currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=108,
        rate_denominator=100,
        valid_from="2026-01-01",
        valid_to="2026-01-31",
    )
    with pytest.raises(ConflictError):
        currency.create_fx_rate(
            cconn,
            from_code="EUR",
            to_code="USD",
            rate_numerator=109,
            rate_denominator=100,
            valid_from="2026-01-15",
        )
    # Adjacent window and the inverse pair are both fine.
    currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=110,
        rate_denominator=100,
        valid_from="2026-02-01",
    )
    currency.create_fx_rate(
        cconn,
        from_code="USD",
        to_code="EUR",
        rate_numerator=92,
        rate_denominator=100,
        valid_from="2026-01-01",
        valid_to="2026-01-31",
    )
    currency.retire_fx_rate(cconn, int(first["id"]))
    replacement = currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=107,
        rate_denominator=100,
        valid_from="2026-01-01",
        valid_to="2026-01-31",
    )
    assert replacement["rate_numerator"] == 107
    with pytest.raises(ValidationError):
        currency.create_fx_rate(
            cconn,
            from_code="EUR",
            to_code="EUR",
            rate_numerator=1,
            rate_denominator=1,
            valid_from="2026-03-01",
        )
    with pytest.raises(ValidationError):
        currency.create_fx_rate(
            cconn,
            from_code="EUR",
            to_code="USD",
            rate_numerator=0,
            rate_denominator=100,
            valid_from="2026-03-01",
        )


def test_convert_minor_exact_half_up_and_minor_units() -> None:
    # 150.00 EUR at 1.08 = 162.00 USD.
    assert (
        currency.convert_minor(
            15_000,
            rate_numerator=108,
            rate_denominator=100,
            from_minor_units=2,
            to_minor_units=2,
        )
        == 16_200
    )
    # Half a cent rounds up; just below rounds down; negative mirrors.
    assert (
        currency.convert_minor(
            50, rate_numerator=1, rate_denominator=100, from_minor_units=2, to_minor_units=2
        )
        == 1
    )
    assert (
        currency.convert_minor(
            49, rate_numerator=1, rate_denominator=100, from_minor_units=2, to_minor_units=2
        )
        == 0
    )
    assert (
        currency.convert_minor(
            -50, rate_numerator=1, rate_denominator=100, from_minor_units=2, to_minor_units=2
        )
        == -1
    )
    # 10000 JPY (0 minor units) at 1/150 USD per yen = 66.67 USD.
    assert (
        currency.convert_minor(
            10_000,
            rate_numerator=1,
            rate_denominator=150,
            from_minor_units=0,
            to_minor_units=2,
        )
        == 6_667
    )
    # 1.234 KWD (3 minor units) at 13/4 USD per dinar = 4.01 USD.
    assert (
        currency.convert_minor(
            1_234,
            rate_numerator=13,
            rate_denominator=4,
            from_minor_units=3,
            to_minor_units=2,
        )
        == 401
    )
    with pytest.raises(ValidationError):
        currency.convert_minor(
            True,  # type: ignore[arg-type]
            rate_numerator=1,
            rate_denominator=1,
            from_minor_units=2,
            to_minor_units=2,
        )


def test_resolve_fx_direct_inverse_and_missing(cconn: sqlite3.Connection) -> None:
    currency.create_currency(cconn, code="USD", name="US dollar", is_base=True)
    currency.create_currency(cconn, code="EUR", name="Euro")
    currency.create_fx_rate(
        cconn,
        from_code="USD",
        to_code="EUR",
        rate_numerator=92,
        rate_denominator=100,
        valid_from="2026-01-01",
        valid_to="2026-01-31",
    )
    # Only the inverse pair is priced; it reciprocates exactly.
    assert currency.resolve_fx(
        cconn, from_code="EUR", to_code="USD", on_date=date(2026, 1, 15)
    ) == (100, 92)
    assert (
        currency.resolve_fx(cconn, from_code="EUR", to_code="USD", on_date=date(2026, 2, 1)) is None
    )
    assert currency.resolve_fx(cconn, from_code="EUR", to_code="EUR", on_date=date(2026, 2, 1)) == (
        1,
        1,
    )


def test_unassigned_card_prices_in_base(cconn: sqlite3.Connection) -> None:
    currency.create_currency(cconn, code="USD", name="US dollar", is_base=True)
    result = preview(cconn)
    assert result["currency_code"] == "USD"
    assert result["base_currency_code"] == "USD"
    assert result["fx_rate_numerator"] == 1
    assert result["total_base_cents"] == result["total_cents"] == 16_500


def test_assigned_card_preview_converts(cconn: sqlite3.Connection) -> None:
    setup_eur(cconn)
    result = preview(cconn)
    assert result["currency_code"] == "EUR"
    assert result["base_currency_code"] == "USD"
    # 108/100 reduced.
    assert (result["fx_rate_numerator"], result["fx_rate_denominator"]) == (27, 25)
    assert result["subtotal_cents"] == 15_000
    assert result["subtotal_base_cents"] == 16_200
    assert result["tax_base_cents"] == 1_620
    assert result["total_base_cents"] == 17_820


def test_assigned_card_without_fx_refuses(cconn: sqlite3.Connection) -> None:
    currency.create_currency(cconn, code="USD", name="US dollar", is_base=True)
    currency.create_currency(cconn, code="EUR", name="Euro")
    card = billing.list_rate_cards(cconn)[0]
    currency.assign_rate_card_currency(cconn, rate_card_id=int(card["id"]), currency_code="EUR")
    with pytest.raises(StateError):
        preview(cconn)


def test_assigned_card_without_base_refuses(cconn: sqlite3.Connection) -> None:
    currency.create_currency(cconn, code="EUR", name="Euro")
    card = billing.list_rate_cards(cconn)[0]
    currency.assign_rate_card_currency(cconn, rate_card_id=int(card["id"]), currency_code="EUR")
    with pytest.raises(StateError):
        preview(cconn)


def test_retire_currency_blocked_by_active_card(cconn: sqlite3.Connection) -> None:
    setup_eur(cconn)
    with pytest.raises(StateError):
        currency.retire_currency(cconn, "EUR")
    card = billing.list_rate_cards(cconn)[0]
    currency.clear_rate_card_currency(cconn, rate_card_id=int(card["id"]))
    assert currency.retire_currency(cconn, "EUR")["status"] == "retired"
    with pytest.raises(StateError):
        currency.assign_rate_card_currency(cconn, rate_card_id=int(card["id"]), currency_code="EUR")


def test_invoice_snapshot_at_issue_uses_issue_date_rate(
    cconn: sqlite3.Connection,
) -> None:
    setup_eur(cconn)
    invoice = billing_invoices.generate_invoice(
        cconn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    assert invoice["currency"]["currency_code"] == "EUR"
    assert invoice["currency"]["total_base_cents"] is None
    issued = billing_invoices.issue_invoice(
        cconn, invoice["number"], issued_at="2026-01-11T09:00:00Z"
    )
    snapshot = issued["currency"]
    assert snapshot["snapshotted_at"] != ""
    assert snapshot["total_base_cents"] == 17_820


def test_issue_refused_when_fx_missing_at_issue_date(
    cconn: sqlite3.Connection,
) -> None:
    currency.create_currency(cconn, code="USD", name="US dollar", is_base=True)
    currency.create_currency(cconn, code="EUR", name="Euro")
    currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=108,
        rate_denominator=100,
        valid_from="2026-01-01",
        valid_to="2026-01-31",
    )
    card = billing.list_rate_cards(cconn)[0]
    currency.assign_rate_card_currency(cconn, rate_card_id=int(card["id"]), currency_code="EUR")
    invoice = billing_invoices.generate_invoice(
        cconn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    with pytest.raises(StateError):
        billing_invoices.issue_invoice(cconn, invoice["number"], issued_at="2026-03-01T09:00:00Z")
    # The refused issue rolled back: still a draft.
    assert billing_invoices.get_invoice(cconn, invoice["number"])["status"] == "draft"


def test_draft_adjustment_then_issue_snapshots_adjusted_total(
    cconn: sqlite3.Connection,
) -> None:
    setup_eur(cconn)
    invoice = billing_invoices.generate_invoice(
        cconn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    adjusted = billing_invoices.add_adjustment(
        cconn, invoice["number"], amount_cents=1000, description="Forklift fee"
    )
    assert adjusted["subtotal_cents"] == 16_000
    issued = billing_invoices.issue_invoice(
        cconn, invoice["number"], issued_at="2026-01-11T09:00:00Z"
    )
    # (16000 + 1600 tax) EUR at 1.08.
    assert issued["currency"]["subtotal_base_cents"] == 17_280
    assert issued["currency"]["total_base_cents"] == 19_008


def test_revaluation_report_gain_and_missing(cconn: sqlite3.Connection) -> None:
    setup_eur(cconn)
    invoice = billing_invoices.generate_invoice(
        cconn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    billing_invoices.issue_invoice(cconn, invoice["number"], issued_at="2026-01-11T09:00:00Z")
    # February: euro strengthens to 1.10. January rate must end first.
    rates = currency.list_fx_rates(cconn, from_code="EUR", to_code="USD")
    currency.retire_fx_rate(cconn, int(rates[0]["id"]))
    currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=108,
        rate_denominator=100,
        valid_from="2026-01-01",
        valid_to="2026-01-31",
    )
    currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=110,
        rate_denominator=100,
        valid_from="2026-02-01",
        valid_to="2026-02-28",
    )
    report = currency_reports.revaluation_report(cconn, as_of="2026-02-15")
    assert report["invoices"] == 1
    assert report["fx_missing"] == 0
    row = report["rows"][0]
    assert row["outstanding_cents"] == 16_500
    assert row["outstanding_base_snapshot_cents"] == 17_820
    assert row["outstanding_base_current_cents"] == 18_150
    assert row["gain_loss_base_cents"] == 330
    assert report["gain_loss_base_cents"] == 330
    # March has no rate: listed, counted, excluded from totals.
    march = currency_reports.revaluation_report(cconn, as_of="2026-03-15")
    assert march["fx_missing"] == 1
    assert march["rows"][0]["outstanding_base_current_cents"] is None
    assert march["outstanding_base_current_cents"] == 0
    exposure = currency_reports.exposure_report(cconn)
    assert exposure["rows"][0]["currency_code"] == "EUR"
    assert exposure["rows"][0]["outstanding_cents"] == 16_500


def test_prorated_mixed_currencies_refuse(cconn: sqlite3.Connection) -> None:
    setup_eur(cconn)
    # A second card from Jan 6 in USD splits the period across cards.
    currency.create_currency(cconn, code="GBP", name="Pound")
    currency.create_fx_rate(
        cconn,
        from_code="GBP",
        to_code="USD",
        rate_numerator=127,
        rate_denominator=100,
        valid_from="2026-01-01",
    )
    second = make_card(cconn, name="Mid-January", effective_from="2026-01-06")
    currency.assign_rate_card_currency(cconn, rate_card_id=int(second["id"]), currency_code="GBP")
    with pytest.raises(StateError):
        billing_extras_runs.preview_charges_prorated(
            cconn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
        )
    # Same currency on both cards prices fine.
    currency.assign_rate_card_currency(cconn, rate_card_id=int(second["id"]), currency_code="EUR")
    result = billing_extras_runs.preview_charges_prorated(
        cconn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    assert result["currency_code"] == "EUR"
    assert result["total_base_cents"] is not None
