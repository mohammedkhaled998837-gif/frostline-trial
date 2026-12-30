"""Adversarial review round 11: yard, currency, shortfall billing.

Each test either proves a defect found by attacking the round-11
domains (races, arithmetic abuse, lifecycle bypass, hostile input
types, preview/issue consistency) or guards an invariant that
already held under the same attack. Race tests use two real
connections to one file database with the round-4 sync hook.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from frostline import (
    billing,
    billing_invoices,
    currency,
    currency_reports,
    dock,
    shortfall_billing,
    sites,
    yard,
)
from frostline import db as db_module
from frostline.contracts_schema import apply_contracts_schema
from frostline.currency_schema import apply_currency_schema
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.shortfall_billing_schema import apply_shortfall_billing_schema
from frostline.yard_schema import apply_yard_schema
from helpers import seed_customer
from review_round4_helpers import assert_one_winner, query, race, sync_at_transaction
from test_shortfall_billing import JANUARY, seeded_january

DAY = "2026-12-20"


# --------------------------------------------------------------------- yard


def seed_yard(conn: sqlite3.Connection) -> None:
    apply_yard_schema(conn)
    sites.create_site(conn, code="MAIN", name="Main cold store")
    sites.create_site(conn, code="OTHER", name="Other cold store")
    dock.create_door(conn, code="DOCK-1", kind="both", site_code="MAIN")
    dock.create_door(conn, code="DOCK-2", kind="both", site_code="OTHER")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    yard.create_spot(conn, code="YARD-01", kind="trailer", site_code="MAIN")
    yard.create_spot(conn, code="YARD-02", kind="trailer", site_code="MAIN")
    yard.create_spot(conn, code="PLUG-01", kind="reefer_plug", site_code="MAIN")
    yard.create_spot(conn, code="PLUG-02", kind="reefer_plug", site_code="MAIN")
    yard.create_vehicle(conn, plate="TRK-100", kind="trailer", carrier_code="FASTHAUL")
    yard.create_vehicle(conn, plate="TRK-101", kind="trailer", carrier_code="FASTHAUL")
    yard.create_vehicle(
        conn,
        plate="RFR-200",
        kind="reefer_trailer",
        carrier_code="FASTHAUL",
        reefer_setpoint_milli=-18_500,
    )


def test_yard_temp_check_obeys_stay_clock(conn: sqlite3.Connection) -> None:
    seed_yard(conn)
    yard.check_in(conn, "RFR-200", "PLUG-01", at=f"{DAY}T08:00:00Z")
    yard.move_vehicle(conn, "RFR-200", "PLUG-02", at=f"{DAY}T10:00:00Z")
    # A check backdated before the move rewrites the stay's history.
    with pytest.raises(ValidationError, match="previous event"):
        yard.record_temp_check(conn, "RFR-200", temp_milli=-18_000, at=f"{DAY}T09:00:00Z")
    yard.record_temp_check(conn, "RFR-200", temp_milli=-18_000, at=f"{DAY}T11:00:00Z")
    # And later events cannot precede that check either.
    with pytest.raises(ValidationError, match="previous event"):
        yard.check_out(conn, "RFR-200", at=f"{DAY}T10:30:00Z")
    with pytest.raises(ValidationError, match="previous event"):
        yard.move_vehicle(conn, "RFR-200", "PLUG-01", at=f"{DAY}T10:30:00Z")
    departed = yard.check_out(conn, "RFR-200", at=f"{DAY}T12:00:00Z")
    assert departed["status"] == "departed"


def test_yard_check_in_cannot_overlap_departed_stay(conn: sqlite3.Connection) -> None:
    seed_yard(conn)
    yard.check_in(conn, "TRK-100", "YARD-01", at=f"{DAY}T08:00:00Z")
    yard.check_out(conn, "TRK-100", at=f"{DAY}T12:00:00Z")
    # Backdating a fresh (still open) stay into the departed stay's
    # window puts one vehicle in two places at once in the record.
    with pytest.raises(ConflictError, match="overlaps"):
        yard.check_in(conn, "TRK-100", "YARD-02", at=f"{DAY}T10:00:00Z")
    # Same for the spot: another vehicle cannot have held it then.
    with pytest.raises(ConflictError, match="overlaps"):
        yard.check_in(conn, "TRK-101", "YARD-01", at=f"{DAY}T10:00:00Z")
    # Adjacency at the check-out instant is clean.
    stay = yard.check_in(conn, "TRK-101", "YARD-01", at=f"{DAY}T12:00:00Z")
    assert stay["status"] == "parked"


def test_yard_appointment_must_be_at_spot_site(conn: sqlite3.Connection) -> None:
    seed_yard(conn)
    booked = dock.book_appointment(
        conn,
        door_code="DOCK-2",
        carrier_code="FASTHAUL",
        kind="receive",
        window_start=f"{DAY}T09:00:00Z",
        window_end=f"{DAY}T11:00:00Z",
    )
    with pytest.raises(ConflictError, match="site"):
        yard.check_in(
            conn,
            "TRK-100",
            "YARD-01",
            at=f"{DAY}T08:00:00Z",
            appointment_number=str(booked["number"]),
        )
    yard.check_in(conn, "TRK-100", "YARD-01", at=f"{DAY}T08:00:00Z")
    with pytest.raises(ConflictError, match="site"):
        yard.link_appointment(conn, "TRK-100", str(booked["number"]))


def test_yard_hostile_timestamps_are_typed(conn: sqlite3.Connection) -> None:
    seed_yard(conn)
    for bad in ("", 0, False, 123, ["2026-12-20"]):
        with pytest.raises(ValidationError):
            yard.check_in(conn, "TRK-100", "YARD-01", at=bad)  # type: ignore[arg-type]
    yard.check_in(conn, "TRK-100", "YARD-01", at=f"{DAY}T08:00:00Z")
    with pytest.raises(ValidationError):
        yard.dwell_report(conn, since=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        yard.reefer_report(conn, as_of=object())  # type: ignore[arg-type]


def test_yard_double_park_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "race.db"
    seed = db_module.connect(path)
    seed_yard(seed)
    seed.commit()
    seed.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: yard.check_in(c, "TRK-100", "YARD-01", at=f"{DAY}T08:00:00Z"),
            lambda c: yard.check_in(c, "TRK-101", "YARD-01", at=f"{DAY}T08:00:00Z"),
        ],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM yard_stays WHERE status = 'parked'") == [(1,)]


# ----------------------------------------------------------------- currency


def seed_currency(conn: sqlite3.Connection) -> None:
    apply_currency_schema(conn)
    currency.create_currency(conn, code="USD", name="US dollar", is_base=True)
    currency.create_currency(conn, code="EUR", name="Euro")
    currency.create_currency(conn, code="JPY", name="Yen", minor_units=0)


def test_convert_minor_caps_rate_and_minor_units() -> None:
    # A hostile minor-unit exponent must not turn conversion into a
    # memory exhaustion (10 ** 10**9) or a silent nonsense result.
    for kwargs in (
        {"from_minor_units": 0, "to_minor_units": 10**9},
        {"from_minor_units": -(10**9), "to_minor_units": 0},
        {"from_minor_units": True, "to_minor_units": 2},
        {"from_minor_units": 2, "to_minor_units": 5},
    ):
        with pytest.raises(ValidationError):
            currency.convert_minor(
                100,
                rate_numerator=1,
                rate_denominator=1,
                **kwargs,  # type: ignore[arg-type]
            )
    with pytest.raises(ValidationError):
        currency.convert_minor(
            100,
            rate_numerator=10**30,
            rate_denominator=1,
            from_minor_units=2,
            to_minor_units=2,
        )
    # A result that cannot be stored in a sqlite integer refuses
    # typed instead of leaking an OverflowError at insert time.
    with pytest.raises(ValidationError):
        currency.convert_minor(
            10**15,
            rate_numerator=10**12,
            rate_denominator=1,
            from_minor_units=0,
            to_minor_units=4,
        )
    # Honest conversions still work, including zero-decimal scaling.
    assert (
        currency.convert_minor(
            10_000,
            rate_numerator=150,
            rate_denominator=1,
            from_minor_units=2,
            to_minor_units=0,
        )
        == 15_000
    )


def test_currency_hostile_dates_are_typed(conn: sqlite3.Connection) -> None:
    seed_currency(conn)
    for bad in (123, None, ["2026-01-01"], object()):
        with pytest.raises(ValidationError):
            currency.create_fx_rate(
                conn,
                from_code="EUR",
                to_code="USD",
                rate_numerator=108,
                rate_denominator=100,
                valid_from=bad,  # type: ignore[arg-type]
            )
    for bad_to in (123, None, object()):
        with pytest.raises(ValidationError):
            currency.create_fx_rate(
                conn,
                from_code="EUR",
                to_code="USD",
                rate_numerator=108,
                rate_denominator=100,
                valid_from="2026-01-01",
                valid_to=bad_to,  # type: ignore[arg-type]
            )
    with pytest.raises(ValidationError):
        currency.list_fx_rates(conn, on_date=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        currency_reports.revaluation_report(conn, as_of=123)  # type: ignore[arg-type]


def test_resolve_fx_normalizes_codes_and_date(conn: sqlite3.Connection) -> None:
    seed_currency(conn)
    currency.create_fx_rate(
        conn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=108,
        rate_denominator=100,
        valid_from="2026-01-01",
    )
    assert currency.resolve_fx(conn, from_code="eur", to_code="usd", on_date=date(2026, 1, 15)) == (
        108,
        100,
    )
    assert currency.resolve_fx(conn, from_code="USD", to_code="EUR", on_date=date(2026, 1, 15)) == (
        100,
        108,
    )
    with pytest.raises(ValidationError):
        currency.resolve_fx(
            conn,
            from_code="EUR",
            to_code="USD",
            on_date=datetime(2026, 1, 15, 9, 0),  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        currency.resolve_fx(
            conn,
            from_code="EUR",
            to_code="USD",
            on_date="2026-01-15",  # type: ignore[arg-type]
        )


def test_preview_currency_rejects_retired_and_hostile(conn: sqlite3.Connection) -> None:
    seed_currency(conn)
    seed_customer(conn, "ACME", now="2026-01-01T00:00:00Z")
    card = billing.create_rate_card(
        conn,
        name="Standard 2026",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        tax_rate_bps=1000,
    )
    currency.create_fx_rate(
        conn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=108,
        rate_denominator=100,
        valid_from="2026-01-01",
    )
    currency.assign_rate_card_currency(conn, rate_card_id=int(card["id"]), currency_code="EUR")
    billing.deactivate_rate_card(conn, int(card["id"]))
    currency.retire_currency(conn, "EUR")
    # The card no longer prices (inactive), so retirement was legal;
    # a direct preview against it must still not price in a retired
    # currency as if nothing happened.
    with pytest.raises(StateError, match="retired"):
        currency.preview_currency(
            conn,
            rate_card_ids=[int(card["id"])],
            on_date=date(2026, 1, 15),
            subtotal_cents=10_000,
            tax_cents=1_000,
        )
    for bad_ids in ([True], ["1"], [0], "1", None):
        with pytest.raises(ValidationError):
            currency.preview_currency(
                conn,
                rate_card_ids=bad_ids,  # type: ignore[arg-type]
                on_date=date(2026, 1, 15),
                subtotal_cents=10_000,
                tax_cents=1_000,
            )


def test_persist_invoice_currency_refuses_mismatch(conn: sqlite3.Connection) -> None:
    seed_currency(conn)
    customer_id = seed_customer(conn, "ACME", now="2026-01-01T00:00:00Z")
    cursor = conn.execute(
        "INSERT INTO invoices (customer_id, number, status, period_start, "
        "period_end, subtotal_cents, tax_cents, total_cents, paid_cents, "
        "created_at) VALUES (?, 'INV-2026-9001', 'draft', '2026-01-01', "
        "'2026-01-31', 10000, 1000, 11000, 0, '2026-02-01T00:00:00Z')",
        (customer_id,),
    )
    invoice_id = int(cursor.lastrowid or 0)
    conn.commit()
    preview = {"currency_code": "EUR", "base_currency_code": "USD"}
    currency.persist_invoice_currency(conn, invoice_id=invoice_id, preview=preview)
    conn.commit()
    # Re-persisting the same currency is a no-op; a different one is
    # a preview/issue inconsistency and must not silently keep EUR.
    currency.persist_invoice_currency(conn, invoice_id=invoice_id, preview=preview)
    with pytest.raises(StateError, match="already"):
        currency.persist_invoice_currency(
            conn,
            invoice_id=invoice_id,
            preview={"currency_code": "JPY", "base_currency_code": "USD"},
        )
    with pytest.raises(ValidationError):
        currency.persist_invoice_currency(
            conn,
            invoice_id=True,  # type: ignore[arg-type]
            preview=preview,
        )
    with pytest.raises(ValidationError):
        currency.invoice_currency(conn, True)  # type: ignore[arg-type]
    record = currency.invoice_currency(conn, invoice_id)
    assert record is not None and record["currency_code"] == "EUR"


def test_currency_double_base_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "race.db"
    seed = db_module.connect(path)
    apply_currency_schema(seed)
    seed.commit()
    seed.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: currency.create_currency(c, code="USD", name="Dollar", is_base=True),
            lambda c: currency.create_currency(c, code="EUR", name="Euro", is_base=True),
        ],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM currencies WHERE is_base = 1") == [(1,)]


# ---------------------------------------------------------------- shortfall


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_contracts_schema(conn)
    apply_shortfall_billing_schema(conn)
    return conn


def manual_invoice(
    conn: sqlite3.Connection,
    customer_id: int,
    number: str = "INV-2026-9001",
    status: str = "draft",
) -> int:
    cursor = conn.execute(
        "INSERT INTO invoices (customer_id, number, status, period_start, "
        "period_end, subtotal_cents, tax_cents, total_cents, paid_cents, "
        "created_at) VALUES (?, ?, ?, '2026-01-01', '2026-01-31', "
        "0, 0, 0, 0, '2026-02-01T00:00:00Z')",
        (customer_id, number, status),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def good_ref(contract: dict[str, Any]) -> dict[str, Any]:
    return {
        "contract_id": contract["id"],
        "contract_number": contract["number"],
        "month": "2026-01",
        "shortfall_unit_days": 840,
        "charge_cents": 3360,
        "window_end": "2026-01-31",
    }


def test_shortfall_unicode_month_cannot_double_charge(sconn: sqlite3.Connection) -> None:
    contract = seeded_january(sconn)
    customer_id = int(
        sconn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()["id"]
    )
    first = manual_invoice(sconn, customer_id)
    second = manual_invoice(sconn, customer_id, number="INV-2026-9002")
    ref = good_ref(contract)
    claimed = shortfall_billing.claim_shortfall_charges(
        sconn,
        invoice_id=first,
        invoice_number="INV-2026-9001",
        charges=[ref],
        customer_id=customer_id,
    )
    assert claimed == [f"{contract['number']}:2026-01"]
    # The same month spelled with Arabic-Indic digits is the same
    # month; it must not slip past the charge-once guard as a
    # distinct link row.
    unicode_ref = {**ref, "month": "٢٠٢٦-٠١"}  # noqa: RUF001 - the attack itself
    with pytest.raises(ConflictError):
        shortfall_billing.claim_shortfall_charges(
            sconn,
            invoice_id=second,
            invoice_number="INV-2026-9002",
            charges=[unicode_ref],
            customer_id=customer_id,
        )
    assert len(shortfall_billing.billed_shortfall(sconn)) == 1


def test_shortfall_claim_validates_invoice(sconn: sqlite3.Connection) -> None:
    contract = seeded_january(sconn)
    customer_id = int(
        sconn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()["id"]
    )
    ref = good_ref(contract)
    # A nonexistent invoice id must be a typed refusal, not a raw
    # foreign-key IntegrityError.
    with pytest.raises(ConflictError, match="invoice"):
        shortfall_billing.claim_shortfall_charges(
            sconn,
            invoice_id=999_999,
            invoice_number="INV-2026-9999",
            charges=[ref],
            customer_id=customer_id,
        )
    # Another customer's invoice cannot carry ACME's shortfall, even
    # when the caller forgets to name the expected customer.
    other_id = seed_customer(sconn, "BETA", now="2026-01-01T00:00:00Z")
    foreign = manual_invoice(sconn, other_id, number="INV-2026-9003")
    with pytest.raises(ConflictError, match="customer"):
        shortfall_billing.claim_shortfall_charges(
            sconn,
            invoice_id=foreign,
            invoice_number="INV-2026-9003",
            charges=[ref],
        )
    # A void or already-issued invoice is not a draft being
    # persisted; claiming onto it would charge off-invoice.
    voided = manual_invoice(sconn, customer_id, number="INV-2026-9004", status="void")
    with pytest.raises(ConflictError, match="draft"):
        shortfall_billing.claim_shortfall_charges(
            sconn,
            invoice_id=voided,
            invoice_number="INV-2026-9004",
            charges=[ref],
            customer_id=customer_id,
        )
    issued = manual_invoice(sconn, customer_id, number="INV-2026-9005", status="issued")
    with pytest.raises(ConflictError, match="draft"):
        shortfall_billing.claim_shortfall_charges(
            sconn,
            invoice_id=issued,
            invoice_number="INV-2026-9005",
            charges=[ref],
            customer_id=customer_id,
        )
    # Number/id disagreement is a stale preview, not a claim.
    draft = manual_invoice(sconn, customer_id, number="INV-2026-9006")
    with pytest.raises(ConflictError, match="invoice"):
        shortfall_billing.claim_shortfall_charges(
            sconn,
            invoice_id=draft,
            invoice_number="INV-2026-9007",
            charges=[ref],
            customer_id=customer_id,
        )
    assert shortfall_billing.billed_shortfall(sconn, include_released=True) == []


def test_shortfall_hostile_refs_are_typed(sconn: sqlite3.Connection) -> None:
    contract = seeded_january(sconn)
    customer_id = int(
        sconn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()["id"]
    )
    invoice_id = manual_invoice(sconn, customer_id)
    ref = good_ref(contract)
    for bad in (
        {**ref, "contract_id": 10**30},
        {**ref, "month": "0000-01"},
        {**ref, "charge_cents": 10**30},
    ):
        with pytest.raises(ConflictError):
            shortfall_billing.claim_shortfall_charges(
                sconn,
                invoice_id=invoice_id,
                invoice_number="INV-2026-9001",
                charges=[bad],
                customer_id=customer_id,
            )
    with pytest.raises(ValidationError):
        shortfall_billing.unbilled_shortfall(sconn, customer_code="")
    with pytest.raises(ValidationError):
        shortfall_billing.shortfall_charge_lines(
            sconn,
            customer_id=True,  # type: ignore[arg-type]
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
        )


def test_shortfall_double_claim_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "race.db"
    seed = db_module.connect(path)
    apply_contracts_schema(seed)
    apply_shortfall_billing_schema(seed)
    seeded_january(seed)
    seed.commit()
    seed.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: billing_invoices.generate_invoice(
                c, customer_code="ACME", force=True, **JANUARY
            ),
            lambda c: billing_invoices.generate_invoice(
                c, customer_code="ACME", force=True, **JANUARY
            ),
        ],
    )
    # Both drafts may exist (force), but the shortfall is charged on
    # exactly one of them and linked exactly once.
    assert not any(isinstance(item, BaseException) for item in outcomes), outcomes
    assert query(
        path,
        "SELECT COUNT(*) FROM contract_shortfall_billing WHERE released_at = ''",
    ) == [(1,)]
    assert query(
        path,
        "SELECT COUNT(*) FROM invoice_lines WHERE kind = 'shortfall'",
    ) == [(1,)]
