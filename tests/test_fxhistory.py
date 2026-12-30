"""Service tests for the FX reference-rate history."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from decimal import Decimal

import pytest

from frostline import fxhistory
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.fxhistory_schema import apply_fxhistory_schema


@pytest.fixture()
def fconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_fxhistory_schema(conn)
    yield conn


def _eur_usd(conn: sqlite3.Connection) -> None:
    fxhistory.record_rate(conn, "EUR", "USD", "2026-12-23", "1.0800", source="ECB", actor="ops")
    fxhistory.record_rate(conn, "EUR", "USD", "2026-12-24", "1.0850", source="ECB", actor="ops")
    fxhistory.record_rate(conn, "EUR", "USD", "2026-12-29", "1.0900", source="ECB", actor="ops")


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS fx_reference_rates")
    conn.commit()
    with pytest.raises(DatabaseError, match="fx history tables are missing"):
        fxhistory.record_rate(conn, "EUR", "USD", "2026-12-24", "1.0850")
    apply_fxhistory_schema(conn)
    apply_fxhistory_schema(conn)  # second apply is a no-op
    assert fxhistory.record_rate(conn, "EUR", "USD", "2026-12-24", "1.0850")["rate"] == "1.085"


def test_record_canonicalises_and_audits(fconn: sqlite3.Connection) -> None:
    created = fxhistory.record_rate(
        fconn, " eur ", "usd", "2026-12-24", "1.0850", source=" ECB  daily ", actor="ops"
    )
    assert created["pair"] == "EUR/USD"
    assert created["rate"] == "1.085"
    assert created["source"] == "ECB daily"
    assert created["created_by"] == "ops"
    shown = fxhistory.get_rate(fconn, "EUR", "USD", "2026-12-24")
    assert shown["id"] == created["id"]
    audit = fconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'fx_reference_rate'"
    ).fetchall()
    assert [(entry["action"], entry["entity_id"]) for entry in audit] == [
        ("fx_reference_rate.recorded", "EUR/USD/2026-12-24")
    ]


def test_identity_is_pair_and_date(fconn: sqlite3.Connection) -> None:
    _eur_usd(fconn)
    with pytest.raises(ConflictError, match="already has a reference rate"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", "1.0900", source="Fed")
    inverse = fxhistory.record_rate(fconn, "USD", "EUR", "2026-12-24", "0.9217", source="ECB")
    assert inverse["pair"] == "USD/EUR"
    with pytest.raises(NotFoundError, match="fx reference rate"):
        fxhistory.get_rate(fconn, "EUR", "USD", "2026-12-25")


def test_record_validation(fconn: sqlite3.Connection) -> None:
    for base, quote in (("EU", "USD"), ("EURO", "USD"), ("EUR", "EUR"), ("E1R", "USD")):
        with pytest.raises(ValidationError, match="currenc"):
            fxhistory.record_rate(fconn, base, quote, "2026-12-24", "1.0850")
    for bad_date in ("24-12-2026", "2026-02-30", "", 20261224):
        with pytest.raises(ValidationError, match="rate date"):
            fxhistory.record_rate(fconn, "EUR", "USD", bad_date, "1.0850")  # type: ignore[arg-type]
    for bad_rate in ("0", "-1.0850", "1,0850", "1.0850e0", "", "abc", "0.0000000000001"):
        with pytest.raises(ValidationError, match="rate"):
            fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", bad_rate)
    with pytest.raises(ValidationError, match="exact decimal"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", 1.085)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="rate source"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", "1.0850", source="x" * 121)
    with pytest.raises(ValidationError, match=r"direction-override characters \(U\+202E\)"):
        fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", "1.0850", note="bad\u202enote")
    assert fxhistory.list_rates(fconn) == []
    exact = fxhistory.record_rate(fconn, "EUR", "USD", "2026-12-24", Decimal("1.085000000001"))
    assert exact["rate"] == "1.085000000001"


def test_lookup_is_nearest_prior_never_future(fconn: sqlite3.Connection) -> None:
    _eur_usd(fconn)
    exact = fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-24")
    assert exact["rate"] == "1.085"
    assert exact["exact_match"] is True
    assert exact["age_days"] == 0
    weekend = fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-27")
    assert weekend["date"] == "2026-12-24"
    assert weekend["age_days"] == 3
    assert weekend["exact_match"] is False
    with pytest.raises(NotFoundError, match="on or before"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-22")
    with pytest.raises(NotFoundError, match="on or before"):
        fxhistory.lookup_rate(fconn, "GBP", "USD", "2026-12-27")


def test_lookup_max_age_bound(fconn: sqlite3.Connection) -> None:
    _eur_usd(fconn)
    assert fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-27", max_age_days=3)["age_days"] == 3
    with pytest.raises(StateError, match="over the 2-day bound"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-27", max_age_days=2)
    with pytest.raises(ValidationError, match="max age days"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-27", max_age_days=-1)
    with pytest.raises(ValidationError, match="max age days"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-27", max_age_days=True)  # type: ignore[arg-type]


def test_list_filters_and_pagination(fconn: sqlite3.Connection) -> None:
    _eur_usd(fconn)
    fxhistory.record_rate(fconn, "GBP", "USD", "2026-12-24", "1.2700", source="BoE")
    listed = fxhistory.list_rates(fconn, base_currency="eur")
    assert [entry["date"] for entry in listed] == ["2026-12-29", "2026-12-24", "2026-12-23"]
    ranged = fxhistory.list_rates(fconn, date_from="2026-12-24", date_to="2026-12-24")
    assert [entry["pair"] for entry in ranged] == ["EUR/USD", "GBP/USD"]
    sourced = fxhistory.list_rates(fconn, source="boe")
    assert [entry["pair"] for entry in sourced] == ["GBP/USD"]
    page = fxhistory.list_rates(fconn, base_currency="EUR", limit=2, offset=2)
    assert [entry["date"] for entry in page] == ["2026-12-23"]
    with pytest.raises(ValidationError, match="before date from"):
        fxhistory.list_rates(fconn, date_from="2026-12-25", date_to="2026-12-24")
    with pytest.raises(ValidationError, match="limit"):
        fxhistory.list_rates(fconn, limit=0)


def test_list_pairs_summary(fconn: sqlite3.Connection) -> None:
    _eur_usd(fconn)
    fxhistory.record_rate(fconn, "GBP", "USD", "2026-12-24", "1.2700", source="BoE")
    pairs = fxhistory.list_pairs(fconn)
    assert [(entry["pair"], entry["rates"]) for entry in pairs] == [("EUR/USD", 3), ("GBP/USD", 1)]
    assert pairs[0]["first_date"] == "2026-12-23"
    assert pairs[0]["last_date"] == "2026-12-29"
    assert pairs[0]["latest_rate"] == "1.09"
    assert pairs[0]["latest_source"] == "ECB"


def test_correct_rate_and_no_op(fconn: sqlite3.Connection) -> None:
    _eur_usd(fconn)
    corrected = fxhistory.correct_rate(
        fconn, "EUR", "USD", "2026-12-24", rate="1.0860", source="ECB revised", actor="ops"
    )
    assert corrected["changed"] == ["rate", "source"]
    assert corrected["rate"] == "1.086"
    assert fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-25")["rate"] == "1.086"
    noop = fxhistory.correct_rate(fconn, "EUR", "USD", "2026-12-24", rate="1.08600")
    assert noop["changed"] == []
    actions = [
        entry["action"]
        for entry in fconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'fx_reference_rate' ORDER BY id"
        )
    ]
    assert actions.count("fx_reference_rate.corrected") == 1
    with pytest.raises(NotFoundError, match="fx reference rate"):
        fxhistory.correct_rate(fconn, "EUR", "USD", "2026-12-25", rate="1.0900")


def test_delete_rate(fconn: sqlite3.Connection) -> None:
    _eur_usd(fconn)
    deleted = fxhistory.delete_rate(fconn, "EUR", "USD", "2026-12-24", actor="ops")
    assert deleted == {
        "deleted": True,
        "pair": "EUR/USD",
        "date": "2026-12-24",
        "rate": "1.085",
        "source": "ECB",
    }
    assert fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-24")["date"] == "2026-12-23"
    with pytest.raises(NotFoundError, match="fx reference rate"):
        fxhistory.delete_rate(fconn, "EUR", "USD", "2026-12-24")


def test_convert_amount_exact_and_rounded(fconn: sqlite3.Connection) -> None:
    _eur_usd(fconn)
    converted = fxhistory.convert_amount(fconn, "1250.00", "EUR", "USD", "2026-12-27")
    assert converted["rate"] == "1.085"
    assert converted["rate_date"] == "2026-12-24"
    assert converted["age_days"] == 3
    assert converted["result_exact"] == "1356.25"
    assert converted["result"] == "1356.25"
    half_up = fxhistory.convert_amount(fconn, "0.05", "EUR", "USD", "2026-12-24", places=2)
    assert half_up["result_exact"] == "0.05425"
    assert half_up["result"] == "0.05"
    credit = fxhistory.convert_amount(fconn, "-100", "EUR", "USD", "2026-12-24", places=0)
    assert credit["result"] == "-109"
    assert credit["result_exact"] == "-108.5"
    with pytest.raises(ValidationError, match="exact decimal"):
        fxhistory.convert_amount(fconn, 12.5, "EUR", "USD", "2026-12-24")  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="places"):
        fxhistory.convert_amount(fconn, "1", "EUR", "USD", "2026-12-24", places=13)


def test_corrupt_rows_fail_closed(fconn: sqlite3.Connection) -> None:
    _eur_usd(fconn)
    fconn.execute(
        "UPDATE fx_reference_rates SET rate_text = '1.0850' WHERE rate_date = '2026-12-24'"
    )
    fconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.get_rate(fconn, "EUR", "USD", "2026-12-24")
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.lookup_rate(fconn, "EUR", "USD", "2026-12-24")
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.correct_rate(fconn, "EUR", "USD", "2026-12-24", rate="1.0900")
    fconn.execute(
        "UPDATE fx_reference_rates SET rate_text = '1.085', base_currency = 'eur' "
        "WHERE rate_date = '2026-12-24'"
    )
    fconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        fxhistory.list_rates(fconn)
