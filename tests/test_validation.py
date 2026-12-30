import pytest

from frostline.errors import ValidationError
from frostline.validation import (
    actor_name,
    format_temp,
    optional_email,
    parse_temp_milli,
    require_choice,
    require_code,
    require_email,
    require_non_negative_int,
    require_positive_int,
    require_text,
)


def test_require_text_trims_and_bounds() -> None:
    assert require_text("  Freezer A  ", field="name") == "Freezer A"
    with pytest.raises(ValidationError):
        require_text("   ", field="name")
    with pytest.raises(ValidationError):
        require_text("x" * 201, field="name")


def test_require_code_uppercases() -> None:
    assert require_code("fz-01") == "FZ-01"
    assert require_code("A01/R2") == "A01/R2"
    for bad in ("", "-FZ", "has space", "x" * 65, "code!"):
        with pytest.raises(ValidationError):
            require_code(bad)


def test_email_validation() -> None:
    assert require_email("Ops@Example.COM") == "ops@example.com"
    assert optional_email(None) == ""
    assert optional_email("  ") == ""
    with pytest.raises(ValidationError):
        require_email("not-an-address")


def test_integer_guards() -> None:
    assert require_positive_int(3, field="qty") == 3
    assert require_non_negative_int(0, field="qty") == 0
    with pytest.raises(ValidationError):
        require_positive_int(0, field="qty")
    with pytest.raises(ValidationError):
        require_positive_int(True, field="qty")
    with pytest.raises(ValidationError):
        require_non_negative_int(-1, field="qty")


def test_require_choice() -> None:
    assert require_choice("Frozen", ("frozen", "chilled"), field="class") == "frozen"
    with pytest.raises(ValidationError, match="must be one of"):
        require_choice("warm", ("frozen", "chilled"), field="class")


@pytest.mark.parametrize(
    ("text", "milli"),
    [("-18.5", -18500), ("-18", -18000), ("2.125", 2125), ("0", 0), ("-0.5C", -500)],
)
def test_parse_temp_milli(text: str, milli: int) -> None:
    assert parse_temp_milli(text) == milli


@pytest.mark.parametrize("text", ["warm", "-18.0001", "500", "-500"])
def test_parse_temp_milli_rejects(text: str) -> None:
    with pytest.raises(ValidationError):
        parse_temp_milli(text)


def test_format_temp() -> None:
    assert format_temp(-18500) == "-18.5C"
    assert format_temp(-18000) == "-18.0C"
    assert format_temp(2125) == "2.125C"
    assert format_temp(0) == "0.0C"
    assert format_temp(-500) == "-0.5C"


def test_actor_name_defaults() -> None:
    assert actor_name(None) == "operator"
    assert actor_name("  ") == "operator"
    assert actor_name(" sam ") == "sam"
