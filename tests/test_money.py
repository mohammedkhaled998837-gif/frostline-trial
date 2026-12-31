import pytest

from frostline.errors import ValidationError
from frostline.money import Money, format_cents, format_money, parse_cents, prorate_cents, tax_cents


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("12", 1200),
        ("12.5", 1250),
        ("12.50", 1250),
        ("$12.50", 1250),
        ("1,250.00", 125000),
        ("0.01", 1),
        ("-3.25", -325),
        ("+2.75", 275),
        (" 7 ", 700),
    ],
)
def test_parse_cents_accepts_operator_forms(text: str, cents: int) -> None:
    assert parse_cents(text) == cents


@pytest.mark.parametrize("text", ["", "abc", "12.345", "12.", ".50", "1,25.00", "$", "12,50"])
def test_parse_cents_rejects_ambiguous_forms(text: str) -> None:
    with pytest.raises(ValidationError):
        parse_cents(text)


def test_format_cents_round_trips() -> None:
    for cents in (0, 1, 99, 100, 1250, 125000, -325):
        assert parse_cents(format_cents(cents)) == cents


def test_format_money_includes_currency() -> None:
    assert format_money(1250) == "USD 12.50"
    assert format_money(-50, "EUR") == "EUR -0.50"


def test_tax_cents_rounds_half_up() -> None:
    assert tax_cents(10000, 875) == 875
    assert tax_cents(333, 1000) == 33
    assert tax_cents(335, 1000) == 34
    assert tax_cents(-335, 1000) == -34
    assert tax_cents(10000, 0) == 0


def test_tax_cents_rejects_negative_rate() -> None:
    with pytest.raises(ValidationError):
        tax_cents(1000, -1)


def test_prorate_cents_partial_period() -> None:
    assert prorate_cents(3100, 10, 31) == 1000
    assert prorate_cents(100, 1, 3) == 33
    assert prorate_cents(100, 2, 3) == 67
    assert prorate_cents(-100, 1, 3) == -33


def test_prorate_cents_validates_inputs() -> None:
    with pytest.raises(ValidationError):
        prorate_cents(100, 1, 0)
    with pytest.raises(ValidationError):
        prorate_cents(100, -1, 3)


def test_money_arithmetic() -> None:
    price = Money.parse("12.50")
    assert (price + Money(50)).cents == 1300
    assert (price - Money(250)).cents == 1000
    assert (-price).cents == -1250
    assert price.times(4).cents == 5000
    assert Money.zero().cents == 0
    assert Money(-1).is_negative()
    assert str(price) == "12.50"
