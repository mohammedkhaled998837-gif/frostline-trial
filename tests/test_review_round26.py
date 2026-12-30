"""Adversarial review of the FX reference-rate history (round 26)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from decimal import Decimal

import pytest

from frostline import fxhistory
from frostline.errors import ConflictError, DatabaseError, ValidationError
from frostline.fxhistory_schema import apply_fxhistory_schema


@pytest.fixture()
def fconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_fxhistory_schema(conn)
    yield conn


def _record(conn: sqlite3.Connection) -> None:
    fxhistory.record_rate(conn, "EUR", "USD", "2026-12-24", "1.0850", source="ECB", actor="ops")


def test_convert_result_exact_is_never_rounded_by_presentation(
    fconn: sqlite3.Connection,
) -> None:
    # Amount and rate are both inside their bounds, but the exact
    # product carries far more than 28 significant digits; presenting
    # it must not silently round through the default decimal context.
    fxhistory.record_rate(
        fconn, "EUR", "USD", "2026-12-24", "987654321098.123456789012", source="ECB"
    )
    converted = fxhistory.convert_amount(
        fconn, "123456789012345.123456", "EUR", "USD", "2026-12-24", places=12
    )
    assert converted["result_exact"] == "121932631136941990426559871.566457834484265472"
    assert converted["result"] == "121932631136941990426559871.566457834484"


def test_trailing_zeros_do_not_count_as_decimal_places(fconn: sqlite3.Connection) -> None:
    # The value is what matters, not how many zeros were typed after
    # it: 1.085 written with ten trailing zeros is still 1.085.
    created = fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", "1.0850000000000")
    assert created["rate"] == "1.085"
    tiny = fxhistory.record_rate(fconn, "GBP", "USD", "2026-12-24", "0.0000000000010")
    assert tiny["rate"] == "0.000000000001"
    converted = fxhistory.convert_amount(fconn, "1.0000000", "EUR", "USD", "2026-12-24")
    assert converted["amount"] == "1"
    assert converted["result_exact"] == "1.085"
    # A genuinely over-precise value is still refused.
    with pytest.raises(ValidationError, match="decimal places"):
        fxhistory.record_rate(fconn, "CHF", "USD", "2026-12-24", "1.0000000000001")
    with pytest.raises(ValidationError, match="decimal places"):
        fxhistory.convert_amount(fconn, Decimal("1.0000001"), "EUR", "USD", "2026-12-24")


def test_hostile_and_lookalike_text_refused(fconn: sqlite3.Connection) -> None:
    # C1 controls, soft hyphen, and word joiner are invisible or
    # control padding; a Kelvin-sign source or actor shadows the
    # ASCII spelling while looking identical in the audit trail.
    for source in ("ECB\u009fdaily", "ECB\u00addaily", "ECB\u2060daily", "\u212aevin Bank"):
        with pytest.raises(ValidationError, match=r"control|lookalike"):
            fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", "1.0850", source=source)
    with pytest.raises(ValidationError, match=r"control|lookalike"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", "1.0850", note="bad\u009fnote")
    for actor in ("\u212aevin", "ops\u2060", "ops\u009f"):
        with pytest.raises(ValidationError, match=r"control|lookalike"):
            fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", "1.0850", actor=actor)
    assert fxhistory.list_rates(fconn) == []
    # Genuine non-ASCII provenance still records.
    created = fxhistory.record_rate(
        fconn, "EUR", "USD", "2026-12-24", "1.0850", source="البنك المركزي", actor="سارة"
    )
    assert created["source"] == "البنك المركزي"
    assert created["created_by"] == "سارة"


def test_source_length_judged_after_spacing_collapse(fconn: sqlite3.Connection) -> None:
    created = fxhistory.record_rate(
        fconn, "EUR", "USD", "2026-12-24", "1.0850", source="ECB" + " " * 200 + "daily"
    )
    assert created["source"] == "ECB daily"
    with pytest.raises(ValidationError, match="rate source"):
        fxhistory.record_rate(fconn, "GBP", "USD", "2026-12-24", "1.27", source="x" * 121)


def test_corrupt_actor_rows_fail_closed(fconn: sqlite3.Connection) -> None:
    _record(fconn)
    for field, value in (
        ("created_by", ""),
        ("updated_by", ""),
        ("created_by", " ops "),
        ("updated_by", "\u212aevin"),
        ("created_by", "x" * 81),
    ):
        fconn.execute(f"UPDATE fx_reference_rates SET {field} = ?", (value,))
        fconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            fxhistory.get_rate(fconn, "EUR", "USD", "2026-12-24")
        fconn.execute("UPDATE fx_reference_rates SET created_by = 'ops', updated_by = 'ops'")
        fconn.commit()
    assert fxhistory.get_rate(fconn, "EUR", "USD", "2026-12-24")["created_by"] == "ops"


def test_corrupt_duplicate_identity_fails_closed(fconn: sqlite3.Connection) -> None:
    _record(fconn)
    # The unique index is case-sensitive, so a hand-restored twin with
    # lower-case codes can sit beside the canonical row. Reads and
    # writes for that identity must not silently pick one of them.
    fconn.execute(
        "INSERT INTO fx_reference_rates (base_currency, quote_currency, rate_date, "
        "rate_text, source, note, created_at, created_by, updated_at, updated_by) "
        "VALUES ('eur', 'usd', '2026-12-24', '9.99', 'ECB', '', "
        "'2026-12-24T00:00:00Z', 'ops', '2026-12-24T00:00:00Z', 'ops')"
    )
    fconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.get_rate(fconn, "EUR", "USD", "2026-12-24")
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-27")
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.correct_rate(fconn, "EUR", "USD", "2026-12-24", rate="1.09")
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.delete_rate(fconn, "EUR", "USD", "2026-12-24")


def test_record_over_corrupt_twin_fails_closed(fconn: sqlite3.Connection) -> None:
    fconn.execute(
        "INSERT INTO fx_reference_rates (base_currency, quote_currency, rate_date, "
        "rate_text, source, note, created_at, created_by, updated_at, updated_by) "
        "VALUES ('eur', 'usd', '2026-12-24', '9.99', 'ECB', '', "
        "'2026-12-24T00:00:00Z', 'ops', '2026-12-24T00:00:00Z', 'ops')"
    )
    fconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", "1.0850", source="ECB")
    # Nothing was written beside the corrupt row.
    rows = fconn.execute("SELECT COUNT(*) AS n FROM fx_reference_rates").fetchone()
    assert rows["n"] == 1


def test_lookup_judges_corrupt_pair_rows(fconn: sqlite3.Connection) -> None:
    _record(fconn)
    # A non-canonical stored date sorts after the requested date as
    # text, so a text-ordered nearest-prior query would skip this
    # row and silently answer from the older valid rate.
    fconn.execute(
        "INSERT INTO fx_reference_rates (base_currency, quote_currency, rate_date, "
        "rate_text, source, note, created_at, created_by, updated_at, updated_by) "
        "VALUES ('EUR', 'USD', '2026-12-9', '9.99', 'ECB', '', "
        "'2026-12-24T00:00:00Z', 'ops', '2026-12-24T00:00:00Z', 'ops')"
    )
    fconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-27")


def test_guards_kept(fconn: sqlite3.Connection) -> None:
    _record(fconn)
    with pytest.raises(ConflictError, match="already has a reference rate"):
        fxhistory.record_rate(fconn, "eur", "usd", "2026-12-24", "1.09")
    with pytest.raises(ValidationError, match="exact decimal"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-25", "\u0661.\u0660\u0668\u0665")
    with pytest.raises(ValidationError, match="limit"):
        fxhistory.list_rates(fconn, limit=10**30)
    assert fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-27")["rate"] == "1.085"
