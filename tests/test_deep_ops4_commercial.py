"""Deep boundary tests: FX conversion and currency reports.

Split from test_deep_ops4 at the currency seam (600-line cap).
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import date
from fractions import Fraction

import pytest

from frostline import billing, billing_invoices, currency, currency_reports
from frostline.currency_schema import apply_currency_schema
from frostline.errors import ConflictError, ValidationError
from test_currency import make_card as currency_make_card
from test_currency import preview as currency_preview
from test_currency import seed_activity as currency_seed_activity
from test_currency import setup_eur

# -- currency: FX conversion boundaries ------------------------------


@pytest.fixture()
def cconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_currency_schema(conn)
    currency_seed_activity(conn)
    currency_make_card(conn)
    yield conn


@pytest.mark.parametrize(
    "case",
    [
        (0, 108, 100, 2, 2, 0),
        (1, 1, 2, 2, 2, 1),  # exactly half a minor unit rounds up
        (1, 49, 100, 2, 2, 0),  # just below half rounds down
        (1, 51, 100, 2, 2, 1),
        (-1, 1, 2, 2, 2, -1),  # negative ties go away from zero
        (-1, 49, 100, 2, 2, 0),
        (3, 1, 2, 2, 2, 2),  # 1.5 -> 2, not banker's rounding
        (5, 1, 2, 2, 2, 3),  # 2.5 -> 3
        (1, 1, 1, 0, 4, 10_000),  # widest exponent gain
        (15_000, 1, 1, 4, 0, 2),  # 1.5 major -> 2
        (14_999, 1, 1, 4, 0, 1),
        (5_000, 1, 1, 4, 0, 1),  # 0.5 -> 1
        (4_999, 1, 1, 4, 0, 0),
        (1, 1, 3, 2, 2, 0),
        (2, 1, 3, 2, 2, 1),
        (10**15, 1, 1, 2, 2, 10**15),  # amount cap itself is allowed
    ],
)
def test_convert_minor_half_up_matrix(case: tuple[int, int, int, int, int, int]) -> None:
    amount, numerator, denominator, from_units, to_units, expected = case
    assert (
        currency.convert_minor(
            amount,
            rate_numerator=numerator,
            rate_denominator=denominator,
            from_minor_units=from_units,
            to_minor_units=to_units,
        )
        == expected
    )


def test_convert_minor_rejects_over_cap_and_bad_rate_parts() -> None:
    with pytest.raises(ValidationError):
        currency.convert_minor(
            10**15 + 1, rate_numerator=1, rate_denominator=1, from_minor_units=2, to_minor_units=2
        )
    with pytest.raises(ValidationError):
        currency.convert_minor(
            -(10**15) - 1,
            rate_numerator=1,
            rate_denominator=1,
            from_minor_units=2,
            to_minor_units=2,
        )
    for numerator, denominator in ((0, 1), (1, 0), (-1, 1), (1, -1), (True, 1)):
        with pytest.raises(ValidationError):
            currency.convert_minor(
                100,
                rate_numerator=numerator,  # type: ignore[arg-type]
                rate_denominator=denominator,
                from_minor_units=2,
                to_minor_units=2,
            )


def test_convert_minor_seeded_against_fraction_model() -> None:
    rng = random.Random(4242)
    for _ in range(300):
        amount = rng.randint(-(10**9), 10**9)
        numerator = rng.randint(1, 10**6)
        denominator = rng.randint(1, 10**6)
        from_units = rng.randint(0, 4)
        to_units = rng.randint(0, 4)
        exact = Fraction(amount * numerator, denominator) * Fraction(10) ** (to_units - from_units)
        # Half-up away from zero on the exact rational.
        floor = exact.numerator // exact.denominator
        remainder = exact - floor
        if exact >= 0:
            expected = floor + (1 if remainder >= Fraction(1, 2) else 0)
        else:
            expected = -(
                (-exact).numerator // (-exact).denominator
                + (1 if (-exact) % 1 >= Fraction(1, 2) else 0)
            )
        assert (
            currency.convert_minor(
                amount,
                rate_numerator=numerator,
                rate_denominator=denominator,
                from_minor_units=from_units,
                to_minor_units=to_units,
            )
            == expected
        )


def _usd_eur(conn: sqlite3.Connection) -> None:
    currency.create_currency(conn, code="USD", name="US dollar", is_base=True)
    currency.create_currency(conn, code="EUR", name="Euro")


def test_fx_window_boundaries_and_open_end(cconn: sqlite3.Connection) -> None:
    _usd_eur(cconn)
    currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=108,
        rate_denominator=100,
        valid_from="2026-01-10",
        valid_to="2026-01-20",
    )
    resolve = currency.resolve_fx
    assert resolve(cconn, from_code="EUR", to_code="USD", on_date=date(2026, 1, 9)) is None
    assert resolve(cconn, from_code="EUR", to_code="USD", on_date=date(2026, 1, 10)) == (108, 100)
    assert resolve(cconn, from_code="EUR", to_code="USD", on_date=date(2026, 1, 20)) == (108, 100)
    assert resolve(cconn, from_code="EUR", to_code="USD", on_date=date(2026, 1, 21)) is None
    # A single-day window (valid_to == valid_from) is legal.
    currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=109,
        rate_denominator=100,
        valid_from="2026-01-21",
        valid_to="2026-01-21",
    )
    assert resolve(cconn, from_code="EUR", to_code="USD", on_date=date(2026, 1, 21)) == (109, 100)
    currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=110,
        rate_denominator=100,
        valid_from="2026-01-22",
    )
    assert resolve(cconn, from_code="EUR", to_code="USD", on_date=date(2099, 12, 31)) == (110, 100)
    with pytest.raises(ValidationError, match="before valid from"):
        currency.create_fx_rate(
            cconn,
            from_code="USD",
            to_code="EUR",
            rate_numerator=92,
            rate_denominator=100,
            valid_from="2026-02-01",
            valid_to="2026-01-31",
        )


def test_fx_overlap_same_day_and_open_ended(cconn: sqlite3.Connection) -> None:
    _usd_eur(cconn)
    currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=108,
        rate_denominator=100,
        valid_from="2026-01-01",
        valid_to="2026-01-31",
    )
    # Sharing the boundary day overlaps; starting the next day does not.
    with pytest.raises(ConflictError):
        currency.create_fx_rate(
            cconn,
            from_code="EUR",
            to_code="USD",
            rate_numerator=109,
            rate_denominator=100,
            valid_from="2026-01-31",
            valid_to="2026-02-15",
        )
    currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=110,
        rate_denominator=100,
        valid_from="2026-02-01",
    )
    # The open-ended February rate blocks any later bounded rate.
    with pytest.raises(ConflictError):
        currency.create_fx_rate(
            cconn,
            from_code="EUR",
            to_code="USD",
            rate_numerator=111,
            rate_denominator=100,
            valid_from="2027-01-01",
            valid_to="2027-01-31",
        )


def test_fx_rate_part_cap_boundary(cconn: sqlite3.Connection) -> None:
    _usd_eur(cconn)
    created = currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=10**12,
        rate_denominator=10**12,
        valid_from="2026-01-01",
        valid_to="2026-01-31",
    )
    assert created["rate_numerator"] == 10**12
    with pytest.raises(ValidationError):
        currency.create_fx_rate(
            cconn,
            from_code="EUR",
            to_code="USD",
            rate_numerator=10**12 + 1,
            rate_denominator=1,
            valid_from="2026-02-01",
        )


def test_minor_units_range_boundaries(cconn: sqlite3.Connection) -> None:
    assert (
        currency.create_currency(cconn, code="JPY", name="Yen", minor_units=0)["minor_units"] == 0
    )
    assert (
        currency.create_currency(cconn, code="KWD", name="Dinar", minor_units=4)["minor_units"] == 4
    )
    for bad in (-1, 5, True):
        with pytest.raises(ValidationError):
            currency.create_currency(
                cconn,
                code="GBP",
                name="Pound",
                minor_units=bad,  # type: ignore[arg-type]
            )


def test_resolve_fx_direct_beats_inverse_and_retired_falls_back(
    cconn: sqlite3.Connection,
) -> None:
    _usd_eur(cconn)
    currency.create_fx_rate(
        cconn,
        from_code="USD",
        to_code="EUR",
        rate_numerator=92,
        rate_denominator=100,
        valid_from="2026-01-01",
    )
    direct = currency.create_fx_rate(
        cconn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=108,
        rate_denominator=100,
        valid_from="2026-01-01",
    )
    # Both directions priced: the direct rate wins, not the reciprocal.
    assert currency.resolve_fx(
        cconn, from_code="EUR", to_code="USD", on_date=date(2026, 1, 15)
    ) == (
        108,
        100,
    )
    currency.retire_fx_rate(cconn, int(direct["id"]))
    assert currency.resolve_fx(
        cconn, from_code="EUR", to_code="USD", on_date=date(2026, 1, 15)
    ) == (
        100,
        92,
    )


def test_preview_base_figures_reconcile_under_rounding(cconn: sqlite3.Connection) -> None:
    # Rate 1/3 forces sub-cent remainders on subtotal and tax alike;
    # the base total must still be their exact sum.
    setup_eur(cconn, rate=(1, 3))
    result = currency_preview(cconn)
    assert result["subtotal_base_cents"] == 5_000
    assert result["tax_base_cents"] == 500
    assert result["total_base_cents"] == (result["subtotal_base_cents"] + result["tax_base_cents"])


def test_preview_zero_minor_unit_currency(cconn: sqlite3.Connection) -> None:
    currency.create_currency(cconn, code="USD", name="US dollar", is_base=True)
    currency.create_currency(cconn, code="JPY", name="Yen", minor_units=0)
    currency.create_fx_rate(
        cconn,
        from_code="JPY",
        to_code="USD",
        rate_numerator=1,
        rate_denominator=150,
        valid_from="2026-01-01",
    )
    card = billing.list_rate_cards(cconn)[0]
    currency.assign_rate_card_currency(cconn, rate_card_id=int(card["id"]), currency_code="JPY")
    result = currency_preview(cconn)
    # 15000 yen subtotal at 1/150 = 100.00 USD; tax 1500 yen = 10.00.
    assert result["subtotal_base_cents"] == 10_000
    assert result["tax_base_cents"] == 1_000
    assert result["total_base_cents"] == 11_000


def test_revaluation_partial_payment_and_loss(cconn: sqlite3.Connection) -> None:
    setup_eur(cconn)
    invoice = billing_invoices.generate_invoice(
        cconn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    billing_invoices.issue_invoice(cconn, invoice["number"], issued_at="2026-01-11T09:00:00Z")
    billing_invoices.record_payment(
        cconn, invoice["number"], amount_cents=6_500, received_at="2026-01-12T09:00:00Z"
    )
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
        rate_numerator=100,
        rate_denominator=100,
        valid_from="2026-02-01",
    )
    report = currency_reports.revaluation_report(cconn, as_of="2026-02-01")
    row = report["rows"][0]
    assert row["outstanding_cents"] == 10_000
    assert row["outstanding_base_snapshot_cents"] == 10_800
    assert row["outstanding_base_current_cents"] == 10_000
    assert row["gain_loss_base_cents"] == -800
    assert report["gain_loss_base_cents"] == -800
    # Fully paid invoices leave the report entirely.
    billing_invoices.record_payment(
        cconn, invoice["number"], amount_cents=10_000, received_at="2026-02-02T09:00:00Z"
    )
    settled = currency_reports.revaluation_report(cconn, as_of="2026-02-03")
    assert settled["invoices"] == 0
    assert settled["gain_loss_base_cents"] == 0
