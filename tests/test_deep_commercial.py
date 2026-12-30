"""Deep boundary tests for contracts and detention billing."""

from __future__ import annotations

import sqlite3

import pytest

from commercial_helpers import (
    DECEMBER,
    DETENTION_CHARGE,
    JAN_UNIT_DAYS,
    NOW,
    _commercial_schemas,
    active_tier_contract,
    january_preview,
    make_card,
    make_contract,
    seed_activity,
    storage_line,
)
from frostline import billing, contracts, contracts_reports, detention_billing, dock
from frostline.errors import ValidationError
from helpers import seed_customer, seed_receipt

__all__ = ["_commercial_schemas"]


# -- contract tiers: threshold and window boundaries -------------------


@pytest.mark.parametrize(
    ("threshold", "applies"),
    [(JAN_UNIT_DAYS - 1, True), (JAN_UNIT_DAYS, True), (JAN_UNIT_DAYS + 1, False)],
)
def test_tier_threshold_equality(conn: sqlite3.Connection, threshold: int, applies: bool) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = active_tier_contract(conn, threshold=threshold)
    preview = january_preview(conn)
    if applies:
        assert preview["contract_number"] == contract["number"]
        assert preview["contract_tier_min_unit_days"] == threshold
        assert storage_line(preview)["unit_cents"] == 8
        assert storage_line(preview)["amount_cents"] == JAN_UNIT_DAYS * 8
    else:
        assert preview["contract_number"] is None
        assert preview["contract_tier_min_unit_days"] is None
        assert storage_line(preview)["unit_cents"] == 10


@pytest.mark.parametrize(
    ("valid_from", "valid_to", "applies"),
    [
        ("2026-01-01", "2026-01-31", True),  # exactly the period
        ("2025-12-31", "2026-02-01", True),  # one day wider each side
        ("2026-01-02", "2026-12-31", False),  # starts a day late
        ("2026-01-01", "2026-01-30", False),  # ends a day early
    ],
)
def test_contract_window_must_cover_period_edges(
    conn: sqlite3.Connection, valid_from: str, valid_to: str, applies: bool
) -> None:
    seed_activity(conn)
    make_card(conn)
    active_tier_contract(conn, threshold=100, valid_from=valid_from, valid_to=valid_to)
    preview = january_preview(conn)
    assert (preview["contract_number"] is not None) is applies
    assert storage_line(preview)["unit_cents"] == (8 if applies else 10)


def test_partial_period_inside_contract_prices_at_its_own_volume(
    conn: sqlite3.Connection,
) -> None:
    seed_activity(conn)
    make_card(conn)
    # Jan 15-31 stores 60 units for 17 days = 1020 unit-days; a tier
    # at exactly that volume applies to the partial period even
    # though the full month would also reach it.
    active_tier_contract(conn, threshold=1020)
    preview = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-01-15", period_end="2026-01-31"
    )
    assert preview["contract_tier_min_unit_days"] == 1020
    assert storage_line(preview)["qty_units"] == 1020
    assert storage_line(preview)["unit_cents"] == 8
    # One day shorter is 960 unit-days: below the threshold.
    shorter = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-01-16", period_end="2026-01-31"
    )
    assert shorter["contract_number"] is None
    assert storage_line(shorter)["unit_cents"] == 10


def test_highest_tier_at_exact_volume_wins(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = make_contract(conn)
    contracts.add_tier(conn, contract["number"], min_unit_days=1000, storage_cents_per_unit_day=9)
    contracts.add_tier(
        conn, contract["number"], min_unit_days=JAN_UNIT_DAYS, storage_cents_per_unit_day=7
    )
    contracts.add_tier(
        conn, contract["number"], min_unit_days=JAN_UNIT_DAYS + 1, storage_cents_per_unit_day=5
    )
    contracts.activate_contract(conn, contract["number"])
    preview = january_preview(conn)
    assert preview["contract_tier_min_unit_days"] == JAN_UNIT_DAYS
    assert storage_line(preview)["unit_cents"] == 7


# -- shortfall proration edges -----------------------------------------


def test_shortfall_single_covered_day_at_each_month_edge(
    conn: sqlite3.Connection,
) -> None:
    seed_activity(conn)
    make_card(conn)
    # Contract covering only Jan 31: 60 units stored that day.
    late = make_contract(conn, valid_from="2026-01-31", committed_units_per_month=100)
    contracts.activate_contract(conn, late["number"])
    report = contracts_reports.shortfall_report(conn, late["number"], month="2026-01")
    assert report["covered_days"] == 1
    assert report["window_start"] == report["window_end"] == "2026-01-31"
    assert report["committed_unit_days"] == 100
    assert report["actual_unit_days"] == 60
    assert report["shortfall_unit_days"] == 40


def test_shortfall_first_day_only_and_exact_fulfilment(
    conn: sqlite3.Connection,
) -> None:
    seed_activity(conn)
    make_card(conn)
    early = make_contract(
        conn, valid_from="2026-01-01", valid_to="2026-01-01", committed_units_per_month=100
    )
    contracts.activate_contract(conn, early["number"])
    report = contracts_reports.shortfall_report(conn, early["number"], month="2026-01")
    assert report["covered_days"] == 1
    assert report["actual_unit_days"] == 100
    assert report["shortfall_unit_days"] == 0
    assert report["fulfilment_bp"] == 10000
    assert report["shortfall_fee_cents"] == 0


@pytest.mark.parametrize(
    ("month", "valid_to", "covered"),
    [("2026-02", "2026-02-28", 28), ("2028-02", "2028-02-29", 29)],
)
def test_shortfall_february_length_including_leap_year(
    conn: sqlite3.Connection, month: str, valid_to: str, covered: int
) -> None:
    seed_customer(conn, "ACME", now=NOW)
    contract = make_contract(
        conn,
        valid_from=f"{month}-01",
        valid_to=valid_to,
        committed_units_per_month=10,
        shortfall_fee_bps=0,
    )
    contracts.activate_contract(conn, contract["number"])
    report = contracts_reports.shortfall_report(conn, contract["number"], month=month)
    assert report["covered_days"] == covered
    assert report["committed_unit_days"] == 10 * covered
    assert report["actual_unit_days"] == 0
    assert report["fulfilment_bp"] == 0
    # A zero fee rate prices the shortfall at zero, not None.
    assert report["shortfall_fee_cents"] == 0


def test_shortfall_zero_commitment_has_no_fulfilment_ratio(
    conn: sqlite3.Connection,
) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = make_contract(conn, committed_units_per_month=0)
    contracts.activate_contract(conn, contract["number"])
    report = contracts_reports.shortfall_report(conn, contract["number"], month="2026-01")
    assert report["committed_unit_days"] == 0
    assert report["actual_unit_days"] == JAN_UNIT_DAYS
    assert report["shortfall_unit_days"] == 0
    assert report["fulfilment_bp"] is None
    assert report["shortfall_fee_cents"] == 0


@pytest.mark.parametrize("month", ["2026-1", "26-01", "2026/01", "2026-00", "2026-13", ""])
def test_shortfall_month_format_rejected(conn: sqlite3.Connection, month: str) -> None:
    seed_customer(conn, "ACME", now=NOW)
    contract = make_contract(conn)
    contracts.activate_contract(conn, contract["number"])
    with pytest.raises(ValidationError):
        contracts_reports.shortfall_report(conn, contract["number"], month=month)


def test_shortfall_fee_half_cent_rounds_up(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    make_card(conn, storage_cents_per_unit_day=1)
    # One covered day, one committed unit, nothing stored:
    # shortfall 1 unit-day at 1c and 5000 bps is exactly half a cent.
    contract = make_contract(
        conn,
        valid_from="2026-01-01",
        valid_to="2026-01-01",
        committed_units_per_month=1,
        shortfall_fee_bps=5000,
    )
    contracts.activate_contract(conn, contract["number"])
    report = contracts_reports.shortfall_report(conn, contract["number"], month="2026-01")
    assert report["shortfall_unit_days"] == 1
    assert report["shortfall_fee_cents"] == 1


def test_shortfall_fee_just_below_half_cent_rounds_down(
    conn: sqlite3.Connection,
) -> None:
    seed_customer(conn, "ACME", now=NOW)
    make_card(conn, storage_cents_per_unit_day=1)
    contract = make_contract(
        conn,
        valid_from="2026-01-01",
        valid_to="2026-01-01",
        committed_units_per_month=1,
        shortfall_fee_bps=4999,
    )
    contracts.activate_contract(conn, contract["number"])
    report = contracts_reports.shortfall_report(conn, contract["number"], month="2026-01")
    assert report["shortfall_fee_cents"] == 0


@pytest.mark.parametrize(("threshold", "rate"), [(JAN_UNIT_DAYS, 8), (JAN_UNIT_DAYS + 1, 10)])
def test_shortfall_rate_uses_tier_only_when_volume_reaches_it(
    conn: sqlite3.Connection, threshold: int, rate: int
) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = active_tier_contract(conn, threshold=threshold)
    report = contracts_reports.shortfall_report(conn, contract["number"], month="2026-01")
    assert report["storage_rate_cents_per_unit_day"] == rate
    # Shortfall 840 unit-days at 5000 bps: 840 * rate / 2.
    assert report["shortfall_fee_cents"] == 420 * rate


def test_summary_expiring_horizon_edges(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    # 2026-10-02 is exactly 90 days after 2026-07-04; 10-03 is 91.
    inside = make_contract(conn, valid_from="2026-01-01", valid_to="2026-10-02")
    contracts.activate_contract(conn, inside["number"])
    summary = contracts_reports.contracts_summary(conn, on_date="2026-07-04")
    assert [row["number"] for row in summary["expiring"]] == [inside["number"]]
    assert summary["expiring"][0]["days_remaining"] == 90
    day_before = contracts_reports.contracts_summary(conn, on_date="2026-07-03")
    assert day_before["expiring"] == []
    on_last_day = contracts_reports.contracts_summary(conn, on_date="2026-10-02")
    assert on_last_day["expiring"][0]["days_remaining"] == 0
    after = contracts_reports.contracts_summary(conn, on_date="2026-10-03")
    assert after["expiring"] == []


# -- detention: payer resolution order ---------------------------------


@pytest.fixture()
def dock_seeded(conn: sqlite3.Connection) -> dict[str, int]:
    acme_id = seed_customer(conn, "ACME")
    beta_id = seed_customer(conn, "BETA")
    dock.create_door(conn, code="DOCK-1", kind="both")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    make_card(conn)
    return {"acme_id": acme_id, "beta_id": beta_id}


def detained(
    conn: sqlite3.Connection,
    *,
    day: str = "2026-12-20",
    departed: str = "10:35:00",
    rate: int = 85,
    reference_kind: str = "",
    reference_code: str = "",
    door: str = "DOCK-1",
) -> str:
    appointment = dock.book_appointment(
        conn,
        door_code=door,
        carrier_code="FASTHAUL",
        kind="ship",
        window_start=f"{day}T08:00:00Z",
        window_end=f"{day}T10:00:00Z",
        reference_kind=reference_kind,
        reference_code=reference_code,
        detention_rate_cents_per_minute=rate,
    )
    number = str(appointment["number"])
    dock.check_in(conn, number, arrived_at=f"{day}T08:05:00Z")
    dock.complete(conn, number, departed_at=f"{day}T{departed}Z")
    return number


def payer_of(conn: sqlite3.Connection, number: str) -> tuple[str | None, str]:
    report = detention_billing.unbilled_detention(conn, as_of="2026-12-31")
    for entry in report["appointments"]:
        if entry["number"] == number:
            return entry["customer_code"], entry["payer_source"]
    for entry in report["unassigned"]:
        if entry["number"] == number:
            return entry["customer_code"], entry["payer_source"]
    raise AssertionError(f"{number} missing from unbilled report")


def test_payer_from_receipt_reference(
    conn: sqlite3.Connection, dock_seeded: dict[str, int]
) -> None:
    seed_receipt(conn, dock_seeded["beta_id"], "RCV-77")
    number = detained(conn, reference_kind="receipt", reference_code="RCV-77")
    assert payer_of(conn, number) == ("BETA", "receipt")
    preview = detention_billing.preview_detention_billing(conn, customer_code="BETA", **DECEMBER)
    assert preview["appointment_count"] == 1
    assert preview["total_cents"] == DETENTION_CHARGE


def test_assignment_beats_receipt_reference(
    conn: sqlite3.Connection, dock_seeded: dict[str, int]
) -> None:
    seed_receipt(conn, dock_seeded["beta_id"], "RCV-77")
    number = detained(conn, reference_kind="receipt", reference_code="RCV-77")
    detention_billing.assign_detention_customer(
        conn, appointment_number=number, customer_code="ACME"
    )
    assert payer_of(conn, number) == ("ACME", "assigned")


@pytest.mark.parametrize("kind", ["receipt", "order"])
def test_unknown_reference_stays_unassigned(
    conn: sqlite3.Connection, dock_seeded: dict[str, int], kind: str
) -> None:
    number = detained(conn, reference_kind=kind, reference_code="MISSING-1")
    assert payer_of(conn, number) == (None, "")
    for code in ("ACME", "BETA"):
        preview = detention_billing.preview_detention_billing(conn, customer_code=code, **DECEMBER)
        assert preview["appointment_count"] == 0
        assert preview["unassigned_count"] == 1


def test_reassignment_moves_unbilled_charge_between_customers(
    conn: sqlite3.Connection, dock_seeded: dict[str, int]
) -> None:
    number = detained(conn)
    detention_billing.assign_detention_customer(
        conn, appointment_number=number, customer_code="ACME"
    )
    moved = detention_billing.assign_detention_customer(
        conn, appointment_number=number, customer_code="BETA"
    )
    assert moved["previous_customer_code"] == "ACME"
    assert payer_of(conn, number) == ("BETA", "assigned")
    acme = detention_billing.unbilled_detention(conn, customer_code="ACME")
    assert acme["appointment_count"] == 0
    beta = detention_billing.unbilled_detention(conn, customer_code="BETA")
    assert beta["total_cents"] == DETENTION_CHARGE


# -- detention: minutes, period, aging boundaries ----------------------


@pytest.mark.parametrize(
    ("departed", "minutes"),
    [
        ("10:00:00", 0),  # exactly at window end: no detention
        ("10:00:01", 1),  # first started minute counts whole
        ("10:01:00", 1),
        ("10:01:01", 2),
        ("10:35:00", 35),
    ],
)
def test_detention_started_minutes(
    conn: sqlite3.Connection, dock_seeded: dict[str, int], departed: str, minutes: int
) -> None:
    number = detained(conn, departed=departed)
    detention_billing.assign_detention_customer(
        conn, appointment_number=number, customer_code="ACME"
    )
    preview = detention_billing.preview_detention_billing(conn, customer_code="ACME", **DECEMBER)
    if minutes == 0:
        assert preview["appointment_count"] == 0
        assert preview["total_cents"] == 0
    else:
        assert preview["appointments"][0]["detention_minutes"] == minutes
        assert preview["total_cents"] == minutes * 85


def test_detention_period_membership_by_departure_date(
    conn: sqlite3.Connection, dock_seeded: dict[str, int]
) -> None:
    for index, day in enumerate(("2026-10-31", "2026-11-01", "2026-11-30", "2026-12-01")):
        door = f"DOCK-{index + 1}"
        if index:
            dock.create_door(conn, code=door, kind="both")
        number = detained(conn, day=day, door=door)
        detention_billing.assign_detention_customer(
            conn, appointment_number=number, customer_code="ACME"
        )
    preview = detention_billing.preview_detention_billing(
        conn, customer_code="ACME", period_start="2026-11-01", period_end="2026-11-30"
    )
    # Only the Nov 1 and Nov 30 departures belong to November.
    assert preview["appointment_count"] == 2
    assert preview["total_cents"] == 2 * DETENTION_CHARGE
    departed = [entry["departed_at"][:10] for entry in preview["appointments"]]
    assert departed == ["2026-11-01", "2026-11-30"]


def test_unbilled_aging_bucket_boundaries(
    conn: sqlite3.Connection, dock_seeded: dict[str, int]
) -> None:
    # Ages against 2026-12-25: 0, 7, 8, 30, 31, 90, 91 days.
    days = (
        "2026-12-25",
        "2026-12-18",
        "2026-12-17",
        "2026-11-25",
        "2026-11-24",
        "2026-09-26",
        "2026-09-25",
    )
    for index, day in enumerate(days):
        door = f"DOCK-{index + 1}"
        if index:
            dock.create_door(conn, code=door, kind="both")
        number = detained(conn, day=day, door=door)
        detention_billing.assign_detention_customer(
            conn, appointment_number=number, customer_code="ACME"
        )
    report = detention_billing.unbilled_detention(conn, as_of="2026-12-25")
    assert report["buckets"] == {"0-7": 2, "8-30": 2, "31-90": 2, "90+": 1}
    assert report["bucket_cents"] == {
        "0-7": 2 * DETENTION_CHARGE,
        "8-30": 2 * DETENTION_CHARGE,
        "31-90": 2 * DETENTION_CHARGE,
        "90+": DETENTION_CHARGE,
    }
    ages = sorted(entry["age_days"] for entry in report["appointments"])
    assert ages == [0, 7, 8, 30, 31, 90, 91]
    assert report["total_cents"] == 7 * DETENTION_CHARGE
    assert report["unassigned_count"] == 0


def test_unassigned_aging_and_future_departure_floors_at_zero(
    conn: sqlite3.Connection, dock_seeded: dict[str, int]
) -> None:
    old = detained(conn, day="2026-09-01")
    dock.create_door(conn, code="DOCK-2", kind="both")
    recent = detained(conn, day="2026-12-20", door="DOCK-2")
    # as_of before the recent departure: its age floors at zero.
    report = detention_billing.unbilled_detention(conn, as_of="2026-12-19")
    assert report["appointment_count"] == 0
    assert report["unassigned_count"] == 2
    by_number = {entry["number"]: entry for entry in report["unassigned"]}
    assert by_number[old]["age_days"] == 109
    assert by_number[recent]["age_days"] == 0
    assert report["unassigned_cents"] == 2 * DETENTION_CHARGE
    # A customer-filtered report never carries the unassigned section.
    filtered = detention_billing.unbilled_detention(conn, customer_code="ACME")
    assert filtered["unassigned"] == []
    assert filtered["unassigned_count"] == 0
