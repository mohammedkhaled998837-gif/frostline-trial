"""Customer contracts: lifecycle, tiers, billing hook, shortfall."""

from __future__ import annotations

import sqlite3

import pytest

from frostline import billing, contracts, contracts_reports
from frostline.contracts_schema import apply_contracts_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from helpers import seed_customer

NOW = "2026-01-01T00:00:00Z"


@pytest.fixture(autouse=True)
def _contracts_schema(conn: sqlite3.Connection) -> None:
    apply_contracts_schema(conn)


def seed_activity(conn: sqlite3.Connection) -> int:
    """ACME receives 100 units Jan 1; 40 picked/shipped Jan 11.

    January unit-days are 10*100 + 21*60 = 2260 (see test_billing),
    receiving 100, picking 40, one shipped order.
    """
    customer_id = seed_customer(conn, "ACME", now=NOW)
    product = conn.execute(
        "INSERT INTO products (customer_id, sku, name, created_at) VALUES (?, 'PEAS', 'Peas', ?)",
        (customer_id, NOW),
    )
    lot = conn.execute(
        "INSERT INTO lots (product_id, lot_code, created_at) VALUES (?, 'L1', ?)",
        (int(product.lastrowid or 0), NOW),
    )
    lot_id = int(lot.lastrowid or 0)
    for kind, qty, day in (
        ("receive", 100, "2026-01-01"),
        ("pick", -40, "2026-01-11"),
        ("ship", -40, "2026-01-11"),
    ):
        conn.execute(
            "INSERT INTO movements (kind, lot_id, qty_units, created_at) VALUES (?, ?, ?, ?)",
            (kind, lot_id, qty, f"{day}T08:00:00Z"),
        )
    conn.execute(
        "INSERT INTO orders (customer_id, reference, status, shipped_at, created_at) "
        "VALUES (?, 'ORD-1', 'shipped', '2026-01-11T10:00:00Z', ?)",
        (customer_id, NOW),
    )
    conn.commit()
    return customer_id


def make_card(conn: sqlite3.Connection) -> dict:
    return billing.create_rate_card(
        conn,
        name="Standard 2026",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        tax_rate_bps=1000,
    )


def make_contract(conn: sqlite3.Connection, **overrides: object) -> dict:
    params: dict = {
        "customer_code": "ACME",
        "valid_from": "2026-01-01",
        "valid_to": "2026-12-31",
        "committed_units_per_month": 100,
        "shortfall_fee_bps": 5000,
        "sla_reference": "SLA-GOLD",
    }
    params.update(overrides)
    return contracts.create_contract(conn, **params)


def active_contract_with_tier(conn: sqlite3.Connection) -> dict:
    contract = make_contract(conn)
    contracts.add_tier(
        conn,
        contract["number"],
        min_unit_days=2000,
        storage_cents_per_unit_day=8,
        picking_cents_per_unit=25,
    )
    return contracts.activate_contract(conn, contract["number"])


def january_preview(conn: sqlite3.Connection, **kwargs: object) -> dict:
    return billing.preview_charges(
        conn,
        customer_code="ACME",
        period_start="2026-01-01",
        period_end="2026-01-31",
        **kwargs,  # type: ignore[arg-type]
    )


# -- schema guard -----------------------------------------------------


def test_missing_tables_raise_typed_but_billing_still_prices(
    conn: sqlite3.Connection,
) -> None:
    seed_activity(conn)
    make_card(conn)
    conn.execute("DROP TABLE contract_tiers")
    conn.execute("DROP TABLE customer_contracts")
    conn.commit()
    with pytest.raises(DatabaseError):
        contracts.list_contracts(conn)
    preview = january_preview(conn)
    assert preview["contract_number"] is None
    assert preview["subtotal_cents"] == 2260 * 10 + 100 * 50 + 40 * 30 + 500


# -- lifecycle --------------------------------------------------------


def test_create_tier_activate_round_trip(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    contract = active_contract_with_tier(conn)
    assert contract["number"].startswith("CTR-")
    assert contract["status"] == "active"
    assert contract["customer_code"] == "ACME"
    assert contract["sla_reference"] == "SLA-GOLD"
    assert contract["tiers"][0]["min_unit_days"] == 2000
    assert contract["tiers"][0]["receiving_cents_per_unit"] is None
    listed = contracts.list_contracts(conn, customer_code="acme", status="active")
    assert [row["number"] for row in listed] == [contract["number"]]
    with pytest.raises(NotFoundError):
        contracts.get_contract(conn, "CTR-2026-9999")


def test_overlap_guard_and_adjacent_window(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    seed_customer(conn, "BETA", now=NOW)
    make_contract(conn)
    with pytest.raises(ConflictError):
        make_contract(conn, valid_from="2026-06-01", valid_to="2027-05-31")
    adjacent = make_contract(conn, valid_from="2027-01-01", valid_to="2027-12-31")
    assert adjacent["status"] == "draft"
    other_customer = make_contract(conn, customer_code="BETA")
    assert other_customer["customer_code"] == "BETA"


def test_draft_amendment_and_active_immutability(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    contract = make_contract(conn)
    amended = contracts.update_draft(
        conn, contract["number"], committed_units_per_month=120, sla_reference="SLA-PLAT"
    )
    assert amended["committed_units_per_month"] == 120
    assert amended["sla_reference"] == "SLA-PLAT"
    contracts.activate_contract(conn, contract["number"])
    with pytest.raises(StateError):
        contracts.update_draft(conn, contract["number"], committed_units_per_month=1)
    with pytest.raises(StateError):
        contracts.add_tier(conn, contract["number"], min_unit_days=10, storage_cents_per_unit_day=1)
    with pytest.raises(StateError):
        contracts.activate_contract(conn, contract["number"])


def test_tier_validation(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    contract = make_contract(conn)
    with pytest.raises(ValidationError):
        contracts.add_tier(conn, contract["number"], min_unit_days=100)
    with pytest.raises(ValidationError):
        contracts.add_tier(conn, contract["number"], min_unit_days=0, storage_cents_per_unit_day=8)
    contracts.add_tier(conn, contract["number"], min_unit_days=100, storage_cents_per_unit_day=8)
    with pytest.raises(ConflictError):
        contracts.add_tier(conn, contract["number"], min_unit_days=100, picking_cents_per_unit=20)
    removed = contracts.remove_tier(conn, contract["number"], min_unit_days=100)
    assert removed["tiers"] == []
    with pytest.raises(NotFoundError):
        contracts.remove_tier(conn, contract["number"], min_unit_days=100)


def test_create_validation(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    with pytest.raises(ValidationError):
        make_contract(conn, valid_from="2026-12-31", valid_to="2026-01-01")
    with pytest.raises(ValidationError):
        make_contract(conn, shortfall_fee_bps=10001)
    with pytest.raises(ValidationError):
        make_contract(conn, committed_units_per_month=-1)
    with pytest.raises(NotFoundError):
        make_contract(conn, customer_code="NOPE")


def test_terminate_and_expire_guards(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    contract = active_contract_with_tier(conn)
    with pytest.raises(StateError):
        contracts.expire_contract(conn, contract["number"], on_date="2026-12-31")
    expired = contracts.expire_contract(conn, contract["number"], on_date="2027-01-01")
    assert expired["status"] == "expired"
    with pytest.raises(StateError):
        contracts.terminate_contract(conn, contract["number"], reason="too late")

    draft = make_contract(conn, valid_from="2027-01-01", valid_to="2027-12-31")
    cancelled = contracts.terminate_contract(conn, draft["number"], reason="customer withdrew")
    assert cancelled["status"] == "cancelled"
    assert cancelled["termination_reason"] == "customer withdrew"
    with pytest.raises(StateError):
        contracts.terminate_contract(conn, draft["number"], reason="again")
    # A cancelled window frees the calendar for a replacement.
    replacement = make_contract(conn, valid_from="2027-01-01", valid_to="2027-12-31")
    assert replacement["status"] == "draft"


def test_renewal_copies_terms_and_tiers(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    contract = active_contract_with_tier(conn)
    with pytest.raises(ValidationError):
        contracts.renew_contract(
            conn, contract["number"], valid_from="2026-12-31", valid_to="2027-12-31"
        )
    renewed = contracts.renew_contract(
        conn, contract["number"], valid_from="2027-01-01", valid_to="2027-12-31"
    )
    assert renewed["status"] == "draft"
    assert renewed["renewed_from_number"] == contract["number"]
    assert renewed["committed_units_per_month"] == 100
    assert renewed["sla_reference"] == "SLA-GOLD"
    assert renewed["tiers"][0]["storage_cents_per_unit_day"] == 8
    with pytest.raises(StateError):
        contracts.renew_contract(
            conn, renewed["number"], valid_from="2028-01-01", valid_to="2028-12-31"
        )


# -- billing hook -----------------------------------------------------


def test_tier_overrides_card_field_by_field(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = active_contract_with_tier(conn)
    preview = january_preview(conn)
    assert preview["contract_number"] == contract["number"]
    assert preview["contract_tier_min_unit_days"] == 2000
    lines = {line["kind"]: line for line in preview["lines"]}
    assert lines["storage"]["unit_cents"] == 8
    assert lines["storage"]["amount_cents"] == 2260 * 8
    assert lines["picking"]["unit_cents"] == 25
    # Receiving and shipping were not in the tier: card prices stand.
    assert lines["receiving"]["unit_cents"] == 50
    assert lines["shipping"]["unit_cents"] == 500
    # Settled shortfall fee included in the last term.
    assert preview["subtotal_cents"] == 2260 * 8 + 100 * 50 + 40 * 25 + 500 + 3360


def test_below_threshold_and_explicit_card_use_card(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    card = make_card(conn)
    contract = make_contract(conn)
    contracts.add_tier(conn, contract["number"], min_unit_days=3000, storage_cents_per_unit_day=8)
    contracts.activate_contract(conn, contract["number"])
    preview = january_preview(conn)
    assert preview["contract_number"] is None
    assert preview["subtotal_cents"] == 2260 * 10 + 100 * 50 + 40 * 30 + 500 + 4200

    # Lower the threshold in a fresh contract: explicit card still wins.
    contracts.terminate_contract(conn, contract["number"], reason="repriced")
    active_contract_with_tier(conn)
    explicit = january_preview(conn, rate_card_id=int(card["id"]))
    assert explicit["contract_number"] is None
    assert explicit["subtotal_cents"] == 2260 * 10 + 100 * 50 + 40 * 30 + 500 + 3360


def test_highest_reached_tier_wins(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = make_contract(conn)
    contracts.add_tier(conn, contract["number"], min_unit_days=1000, storage_cents_per_unit_day=9)
    contracts.add_tier(conn, contract["number"], min_unit_days=2000, storage_cents_per_unit_day=8)
    contracts.add_tier(conn, contract["number"], min_unit_days=5000, storage_cents_per_unit_day=5)
    contracts.activate_contract(conn, contract["number"])
    preview = january_preview(conn)
    assert preview["contract_tier_min_unit_days"] == 2000
    lines = {line["kind"]: line for line in preview["lines"]}
    assert lines["storage"]["unit_cents"] == 8


def test_contract_must_cover_whole_period(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = make_contract(conn, valid_from="2026-01-15")
    contracts.add_tier(conn, contract["number"], min_unit_days=100, storage_cents_per_unit_day=8)
    contracts.activate_contract(conn, contract["number"])
    preview = january_preview(conn)
    assert preview["contract_number"] is None
    assert preview["subtotal_cents"] == 2260 * 10 + 100 * 50 + 40 * 30 + 500 + 2720


def test_draft_contract_does_not_price(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = make_contract(conn)
    contracts.add_tier(conn, contract["number"], min_unit_days=100, storage_cents_per_unit_day=8)
    preview = january_preview(conn)
    assert preview["contract_number"] is None


# -- shortfall --------------------------------------------------------


def test_shortfall_report_math(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = active_contract_with_tier(conn)
    report = contracts_reports.shortfall_report(conn, contract["number"], month="2026-01")
    assert report["covered_days"] == 31
    assert report["committed_unit_days"] == 3100
    assert report["actual_unit_days"] == 2260
    assert report["shortfall_unit_days"] == 840
    assert report["fulfilment_bp"] == 2260 * 10000 // 3100
    # Tier storage rate 8c, fee 5000 bps: 840 * 8 * 0.5 = 3360.
    assert report["storage_rate_cents_per_unit_day"] == 8
    assert report["shortfall_fee_cents"] == 3360


def test_shortfall_partial_month_and_fulfilled(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = make_contract(conn, valid_from="2026-01-16", committed_units_per_month=10)
    contracts.activate_contract(conn, contract["number"])
    report = contracts_reports.shortfall_report(conn, contract["number"], month="2026-01")
    assert report["covered_days"] == 16
    assert report["committed_unit_days"] == 160
    # Jan 16-31 at 60 units: 960 unit-days, commitment fulfilled.
    assert report["actual_unit_days"] == 960
    assert report["shortfall_unit_days"] == 0
    assert report["shortfall_fee_cents"] == 0
    assert report["fulfilment_bp"] == 10000
    with pytest.raises(ValidationError):
        contracts_reports.shortfall_report(conn, contract["number"], month="2025-12")
    with pytest.raises(ValidationError):
        contracts_reports.shortfall_report(conn, contract["number"], month="2026-13")


def test_shortfall_rejects_draft_and_cancelled(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    contract = make_contract(conn)
    with pytest.raises(StateError):
        contracts_reports.shortfall_report(conn, contract["number"], month="2026-01")
    contracts.terminate_contract(conn, contract["number"], reason="withdrew")
    with pytest.raises(StateError):
        contracts_reports.shortfall_report(conn, contract["number"], month="2026-01")


def test_shortfall_fee_without_rate_is_none(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    contract = make_contract(conn)  # no card, no tier
    contracts.activate_contract(conn, contract["number"])
    report = contracts_reports.shortfall_report(conn, contract["number"], month="2026-01")
    assert report["shortfall_unit_days"] == 840
    assert report["storage_rate_cents_per_unit_day"] is None
    assert report["shortfall_fee_cents"] is None


def test_summary_counts_and_expiring(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME", now=NOW)
    active_contract_with_tier(conn)
    make_contract(conn, valid_from="2027-01-01", valid_to="2027-12-31")
    summary = contracts_reports.contracts_summary(conn, on_date="2026-12-01")
    assert summary["counts"] == {
        "draft": 1,
        "active": 1,
        "expired": 0,
        "cancelled": 0,
    }
    assert len(summary["expiring"]) == 1
    assert summary["expiring"][0]["days_remaining"] == 30
