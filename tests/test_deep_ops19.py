"""Deep boundary tests for the FX reference-rate history."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from frostline import fxhistory
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.fxhistory_schema import apply_fxhistory_schema


@pytest.fixture()
def fconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_fxhistory_schema(conn)
    yield conn


def _record(
    conn: sqlite3.Connection,
    day: str = "2026-12-24",
    rate: str = "1.085",
    *,
    base: str = "EUR",
    quote: str = "USD",
    source: str = "ECB",
) -> dict[str, object]:
    return fxhistory.record_rate(conn, base, quote, day, rate, source=source, actor="ops")


# --- rate and amount decimal boundaries ---------------------------------


@pytest.mark.parametrize(
    ("spelling", "canonical"),
    [
        ("1000000000000", "1000000000000"),  # exactly the 10**12 cap
        ("0.000000000001", "0.000000000001"),  # smallest 12-place rate
        ("0001.0850", "1.085"),  # leading zeros canonicalise away
        (" 2.500 ", "2.5"),  # surrounding space is trimmed
        ("1.0850000000000", "1.085"),  # trailing zeros past 12 places
        ("0.1000000000000", "0.1"),
    ],
)
def test_rate_spellings_canonicalise(
    fconn: sqlite3.Connection, spelling: str, canonical: str
) -> None:
    assert _record(fconn, rate=spelling)["rate"] == canonical


@pytest.mark.parametrize(
    "spelling",
    [
        "1000000000000.000000000001",  # a hair over the cap
        "0.0000000000001",  # 13 significant decimal places
        "+1.085",
        ".5",
        "5.",
        "1_085",
        "١.٠٨٥",  # noqa: RUF001 - non-ASCII digits are not an exact spelling
        "1.085\n2",
    ],
)
def test_rate_spellings_refused(fconn: sqlite3.Connection, spelling: str) -> None:
    with pytest.raises(ValidationError, match="rate"):
        _record(fconn, rate=spelling)
    assert fxhistory.list_rates(fconn) == []


def test_rate_object_types(fconn: sqlite3.Connection) -> None:
    assert _record(fconn, rate="2")["rate"] == "2"
    fxhistory.delete_rate(fconn, "EUR", "USD", "2026-12-24")
    assert fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", 10**12)["rate"] == str(10**12)
    for bad in (True, Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity"), None, [1]):
        with pytest.raises(ValidationError, match="rate"):
            fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-25", bad)  # type: ignore[arg-type]
    # A Decimal in exponent form is judged by value, not spelling.
    assert fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-26", Decimal("1E+2"))["rate"] == (
        "100"
    )
    with pytest.raises(ValidationError, match="decimal places"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-27", Decimal("1E-13"))
    assert (
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-28", Decimal("1.0000000000000"))["rate"]
        == "1"
    )


@pytest.mark.parametrize(
    ("amount", "canonical"),
    [
        ("1000000000000000", "1000000000000000"),  # exactly the 10**15 cap
        ("-1000000000000000", "-1000000000000000"),
        ("0.000001", "0.000001"),  # smallest 6-place amount
        ("1.0000000", "1"),  # trailing zero past 6 places
        ("-0", "0"),  # negative zero presents as zero
        ("-0.000000", "0"),
    ],
)
def test_amount_boundaries(fconn: sqlite3.Connection, amount: str, canonical: str) -> None:
    _record(fconn, rate="1")
    converted = fxhistory.convert_amount(fconn, amount, "EUR", "USD", "2026-12-24")
    assert converted["amount"] == canonical
    assert converted["result_exact"] == canonical


@pytest.mark.parametrize(
    "amount",
    ["1000000000000000.000001", "-1000000000000001", "0.0000001", "+5", ".5", "5.", "1e3"],
)
def test_amount_spellings_refused(fconn: sqlite3.Connection, amount: str) -> None:
    _record(fconn)
    with pytest.raises(ValidationError, match="amount"):
        fxhistory.convert_amount(fconn, amount, "EUR", "USD", "2026-12-24")


def test_amount_object_types(fconn: sqlite3.Connection) -> None:
    _record(fconn, rate="2")
    assert fxhistory.convert_amount(fconn, 7, "EUR", "USD", "2026-12-24")["result"] == "14.00"
    for bad in (True, 1.5, Decimal("NaN"), Decimal("Infinity"), None):
        with pytest.raises(ValidationError, match="amount"):
            fxhistory.convert_amount(fconn, bad, "EUR", "USD", "2026-12-24")  # type: ignore[arg-type]


# --- conversion exactness and rounding -----------------------------------


def test_convert_product_keeps_every_digit(fconn: sqlite3.Connection) -> None:
    _record(fconn, rate="987654321.123456789012")
    amount = "123456789"
    converted = fxhistory.convert_amount(fconn, amount, "EUR", "USD", "2026-12-24", places=12)
    exact = Fraction(Decimal(amount)) * Fraction(Decimal("987654321.123456789012"))
    assert Fraction(Decimal(converted["result_exact"])) == exact
    assert Fraction(Decimal(converted["result"])) == exact  # 12 places, nothing rounded


def test_convert_extreme_product_is_exact(fconn: sqlite3.Connection) -> None:
    _record(fconn, rate="999999999999.999999999999")
    amount = "999999999999999.999999"
    converted = fxhistory.convert_amount(fconn, amount, "EUR", "USD", "2026-12-24", places=0)
    exact = Fraction(Decimal(amount)) * Fraction(Decimal("999999999999.999999999999"))
    assert Fraction(Decimal(converted["result_exact"])) == exact
    assert abs(Fraction(Decimal(converted["result"])) - exact) <= Fraction(1, 2)


@pytest.mark.parametrize(
    ("amount", "rate", "places", "result", "exact"),
    [
        ("1", "2.5", 0, "3", "2.5"),  # tie rounds half-up
        ("-1", "2.5", 0, "-3", "-2.5"),  # tie rounds away from zero
        ("1", "2.4", 0, "2", "2.4"),
        ("1", "0.125", 2, "0.13", "0.125"),
        ("-1", "0.125", 2, "-0.13", "-0.125"),
        ("1", "0.999999999999", 2, "1.00", "0.999999999999"),  # carry into units
        ("-0.001", "1", 2, "0.00", "-0.001"),  # never a negative zero
        ("0.004", "1", 2, "0.00", "0.004"),
        ("5", "0.000000000001", 12, "0.000000000005", "0.000000000005"),
    ],
)
def test_convert_rounding_ties(  # noqa: PLR0917 - parametrised case fields
    fconn: sqlite3.Connection, amount: str, rate: str, places: int, result: str, exact: str
) -> None:
    _record(fconn, rate=rate)
    converted = fxhistory.convert_amount(fconn, amount, "EUR", "USD", "2026-12-24", places=places)
    assert converted["result"] == result
    assert converted["result_exact"] == exact


def test_convert_places_bounds(fconn: sqlite3.Connection) -> None:
    _record(fconn)
    for bad in (-1, 13, True, 2.0, "2"):
        with pytest.raises(ValidationError, match="places"):
            fxhistory.convert_amount(fconn, "1", "EUR", "USD", "2026-12-24", places=bad)  # type: ignore[arg-type]
    assert (
        fxhistory.convert_amount(fconn, "1", "EUR", "USD", "2026-12-24", places=12)["result"]
        == "1.085000000000"
    )


# --- lookup boundaries ----------------------------------------------------


def test_lookup_calendar_edges_and_leap_days(fconn: sqlite3.Connection) -> None:
    _record(fconn, day="0001-01-01", rate="1.5")
    _record(fconn, day="2024-02-29", rate="1.6")
    _record(fconn, day="2000-02-29", rate="1.7", base="GBP")
    assert fxhistory.lookup_rate(fconn, "EUR", "USD", "0001-01-01")["age_days"] == 0
    far = fxhistory.lookup_rate(fconn, "EUR", "USD", "9999-12-31")
    assert far["date"] == "2024-02-29"
    assert far["age_days"] == (date(9999, 12, 31) - date(2024, 2, 29)).days
    with pytest.raises(ValidationError, match="lookup date"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", "2100-02-29")  # century non-leap
    with pytest.raises(NotFoundError, match="on or before"):
        fxhistory.lookup_rate(fconn, "GBP", "USD", "2000-02-28")


def test_lookup_max_age_exact_bound(fconn: sqlite3.Connection) -> None:
    start = date(2026, 12, 24)
    _record(fconn, day=start.isoformat())
    edge = (start + timedelta(days=36_600)).isoformat()
    assert fxhistory.lookup_rate(fconn, "EUR", "USD", edge, max_age_days=36_600)["age_days"] == (
        36_600
    )
    over = (start + timedelta(days=36_601)).isoformat()
    with pytest.raises(StateError, match="over the 36600-day bound"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", over, max_age_days=36_600)
    with pytest.raises(ValidationError, match="max age days"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", edge, max_age_days=36_601)
    with pytest.raises(ValidationError, match="max age days"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", edge, max_age_days=1.0)  # type: ignore[arg-type]
    # Zero bound means exact publication day only.
    with pytest.raises(StateError, match="over the 0-day bound"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-25", max_age_days=0)


def test_lookup_ignores_other_pairs_and_future(fconn: sqlite3.Connection) -> None:
    _record(fconn, day="2026-12-20", rate="1.01")
    _record(fconn, day="2026-12-30", rate="9.99")
    _record(fconn, day="2026-12-25", rate="8.88", base="USD", quote="EUR")
    found = fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-29")
    assert (found["date"], found["rate"], found["age_days"]) == ("2026-12-20", "1.01", 9)


def test_lookup_corrupt_newest_prior_fails_closed(fconn: sqlite3.Connection) -> None:
    _record(fconn, day="2026-12-20", rate="1.01")
    _record(fconn, day="2026-12-24", rate="1.02")
    fconn.execute(
        "UPDATE fx_reference_rates SET rate_text = '1.020' WHERE rate_date = '2026-12-24'"
    )
    fconn.commit()
    # The older healthy rate is not silently substituted.
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-27")
    # Even a lookup dated before the corrupt row fails closed: the
    # whole pair is judged, so corruption cannot hide behind a date.
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-23")
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.convert_amount(fconn, "10", "EUR", "USD", "2026-12-27")


# --- text, codes, actor ---------------------------------------------------


def test_source_note_actor_boundaries(fconn: sqlite3.Connection) -> None:
    # Source length is judged after whitespace collapse.
    padded = "  " + "x" * 60 + "   " + "y" * 59 + "  "
    created = fxhistory.record_rate(
        fconn, "EUR", "USD", "2026-12-24", "1.085", source=padded, note="a  b", actor=" ops "
    )
    assert created["source"] == "x" * 60 + " " + "y" * 59
    assert created["note"] == "a  b"  # note spacing is preserved
    assert created["created_by"] == "ops"
    with pytest.raises(ValidationError, match="rate source"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-25", "1", source="x" * 121)
    assert (
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-25", "1", note="n" * 500)["note"]
        == "n" * 500
    )
    with pytest.raises(ValidationError, match="rate note"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-26", "1", note="n" * 501)
    for kwargs in ({"source": 5}, {"note": 5}, {"actor": 5}):
        with pytest.raises(ValidationError):
            fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-27", "1", **kwargs)  # type: ignore[arg-type]
    # Tab inside a source collapses; inside a note it is a control character.
    assert (
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-28", "1", source="ECB\tdaily")["source"]
        == "ECB daily"
    )
    with pytest.raises(ValidationError, match="control characters"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-29", "1", note="a\tb")
    with pytest.raises(ValidationError, match="control characters"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-29", "1", actor="bad\u200bactor")
    blank = fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-30", "1", actor="   ")
    assert blank["created_by"] == "operator"


@pytest.mark.parametrize(
    "code",
    [
        "KUR",  # noqa: RUF001 - Kelvin-sign lookalike
        "E R",
        "EU",
        "EURO",
        "E1R",
        "",
        "eur/usd",
    ],
)
def test_currency_code_refusals(fconn: sqlite3.Connection, code: str) -> None:
    with pytest.raises(ValidationError, match="currenc"):
        fxhistory.record_rate(fconn, code, "USD", "2026-12-24", "1.085")
    assert fxhistory.list_rates(fconn) == []


def test_same_currency_after_case_folding(fconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="two different currencies"):
        fxhistory.record_rate(fconn, "eur", " EUR ", "2026-12-24", "1")


# --- correct / delete / list ----------------------------------------------


def test_correct_no_fields_and_clearing(fconn: sqlite3.Connection) -> None:
    created = _record(fconn)
    noop = fxhistory.correct_rate(fconn, "EUR", "USD", "2026-12-24", actor="ops")
    assert noop["changed"] == []
    assert noop["updated_at"] == created["updated_at"]
    cleared = fxhistory.correct_rate(fconn, "EUR", "USD", "2026-12-24", source="", note="")
    assert cleared["changed"] == ["source"]  # note was already empty
    assert cleared["source"] == ""
    noted = fxhistory.correct_rate(fconn, "EUR", "USD", "2026-12-24", note="revised")
    assert noted["changed"] == ["note"]
    actions = [
        row["action"]
        for row in fconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'fx_reference_rate' ORDER BY id"
        )
    ]
    assert actions == [
        "fx_reference_rate.recorded",
        "fx_reference_rate.corrected",
        "fx_reference_rate.corrected",
    ]


def test_correct_validation_precedence(fconn: sqlite3.Connection) -> None:
    # Missing row is reported before the replacement value is judged.
    with pytest.raises(NotFoundError, match="fx reference rate"):
        fxhistory.correct_rate(fconn, "EUR", "USD", "2026-12-24", rate="not-a-rate")
    _record(fconn)
    with pytest.raises(ValidationError, match="rate"):
        fxhistory.correct_rate(fconn, "EUR", "USD", "2026-12-24", rate="0")
    assert fxhistory.get_rate(fconn, "EUR", "USD", "2026-12-24")["rate"] == "1.085"


def test_delete_then_rerecord(fconn: sqlite3.Connection) -> None:
    _record(fconn, rate="1.01")
    fxhistory.delete_rate(fconn, "EUR", "USD", "2026-12-24", actor="ops")
    again = _record(fconn, rate="1.02")
    assert again["rate"] == "1.02"
    actions = [
        row["action"]
        for row in fconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'fx_reference_rate' ORDER BY id"
        )
    ]
    assert actions == [
        "fx_reference_rate.recorded",
        "fx_reference_rate.deleted",
        "fx_reference_rate.recorded",
    ]


def test_list_pagination_tiles_and_filters(fconn: sqlite3.Connection) -> None:
    for offset in range(7):
        day = (date(2026, 12, 20) + timedelta(days=offset)).isoformat()
        _record(fconn, day=day, rate=f"1.0{offset}", source="ECB" if offset % 2 else "")
    seen: list[str] = []
    for page_offset in (0, 3, 6):
        seen += [
            str(entry["date"]) for entry in fxhistory.list_rates(fconn, limit=3, offset=page_offset)
        ]
    assert seen == [f"2026-12-{day}" for day in range(26, 19, -1)]
    assert fxhistory.list_rates(fconn, limit=3, offset=7) == []
    empty_source = fxhistory.list_rates(fconn, source="")
    assert [entry["date"] for entry in empty_source] == [
        "2026-12-26",
        "2026-12-24",
        "2026-12-22",
        "2026-12-20",
    ]
    collapsed = fxhistory.list_rates(fconn, source="  ecb ")
    assert len(collapsed) == 3
    quoted = fxhistory.list_rates(fconn, quote_currency="usd", date_from="2026-12-26")
    assert [entry["date"] for entry in quoted] == ["2026-12-26"]
    with pytest.raises(ValidationError, match="offset"):
        fxhistory.list_rates(fconn, offset=-1)
    with pytest.raises(ValidationError, match="limit"):
        fxhistory.list_rates(fconn, limit=True)  # type: ignore[arg-type]


def test_list_pairs_latest_after_correction(fconn: sqlite3.Connection) -> None:
    _record(fconn, day="2026-12-24", rate="1.01")
    _record(fconn, day="2026-12-29", rate="1.02", source="Fed")
    fxhistory.correct_rate(fconn, "EUR", "USD", "2026-12-29", rate="1.03", source="ECB revised")
    pairs = fxhistory.list_pairs(fconn)
    assert pairs[0]["latest_rate"] == "1.03"
    assert pairs[0]["latest_source"] == "ECB revised"
    assert pairs[0]["rates"] == 2


# --- seeded invariants ----------------------------------------------------


def test_seeded_lookup_matches_brute_force(fconn: sqlite3.Connection) -> None:
    rng = random.Random(20261227)
    pairs = [("EUR", "USD"), ("GBP", "USD"), ("USD", "JPY")]
    recorded: dict[tuple[str, str], list[tuple[date, str]]] = {pair: [] for pair in pairs}
    base_day = date(2026, 1, 1)
    for base, quote in pairs:
        for offset in sorted(rng.sample(range(365), 40)):
            day = base_day + timedelta(days=offset)
            rate = f"{rng.randint(1, 200)}.{rng.randint(0, 999999):06d}"
            _record(fconn, day=day.isoformat(), rate=rate, base=base, quote=quote)
            recorded[(base, quote)].append((day, format(Decimal(rate).normalize(), "f")))
    for _ in range(90):
        base, quote = pairs[rng.randrange(len(pairs))]
        probe = base_day + timedelta(days=rng.randint(-10, 380))
        prior = [entry for entry in recorded[(base, quote)] if entry[0] <= probe]
        if not prior:
            with pytest.raises(NotFoundError, match="on or before"):
                fxhistory.lookup_rate(fconn, base, quote, probe.isoformat())
            continue
        expected_day, expected_rate = max(prior)
        found = fxhistory.lookup_rate(fconn, base, quote, probe.isoformat())
        assert found["date"] == expected_day.isoformat()
        assert found["rate"] == expected_rate
        assert found["age_days"] == (probe - expected_day).days
        assert found["exact_match"] is (probe == expected_day)


def test_seeded_convert_exactness(fconn: sqlite3.Connection) -> None:
    rng = random.Random(4242)
    _record(fconn, day="2026-12-01", rate="1.085")
    for index in range(60):
        day = date(2026, 12, 1) + timedelta(days=index)
        rate = Decimal(rng.randint(1, 10**9)) / Decimal(10**6)
        _record(fconn, day=day.isoformat(), rate=format(rate, "f"), base="GBP")
        amount = Decimal(rng.randint(-(10**12), 10**12)) / Decimal(10**6)
        places = rng.randint(0, 12)
        converted = fxhistory.convert_amount(
            fconn, format(amount, "f"), "GBP", "USD", day.isoformat(), places=places
        )
        exact = Fraction(amount) * Fraction(rate)
        assert Fraction(Decimal(converted["result_exact"])) == exact
        quantum = Fraction(1, 10**places)
        assert abs(Fraction(Decimal(converted["result"])) - exact) <= quantum / 2
        assert converted["rate_date"] == day.isoformat()
        assert converted["age_days"] == 0
