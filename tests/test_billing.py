"""Billing services: rate cards, accrual, and charge previews.

Invoice lifecycle, payments, and reports live in
``test_billing_invoices``; shared seeds in ``billing_helpers``.
"""

from __future__ import annotations

import sqlite3

import pytest

from billing_helpers import (
    make_card,
    seed_customer,
    seed_january_activity,
    seed_lot,
    seed_movement,
    seed_order,
)
from frostline import billing
from frostline.errors import NotFoundError, StateError, ValidationError


def test_create_and_get_rate_card(conn: sqlite3.Connection) -> None:
    seed_customer(conn)
    card = make_card(conn, customer_code="acme", effective_to="2026-12-31")
    assert card["scope"] == "customer"
    assert card["customer_code"] == "ACME"
    assert card["active"] is True
    assert card["storage_display_per_unit_day"] == "USD 0.10"
    assert billing.get_rate_card(conn, card["id"])["name"] == "Standard 2026"
    with pytest.raises(NotFoundError):
        billing.get_rate_card(conn, 999)


def test_rate_card_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="effective to"):
        make_card(conn, effective_from="2026-06-01", effective_to="2026-01-01")
    with pytest.raises(ValidationError, match="storage rate"):
        make_card(conn, storage_cents_per_unit_day=-1)
    with pytest.raises(ValidationError, match="10000 bps"):
        make_card(conn, tax_rate_bps=10001)
    with pytest.raises(NotFoundError):
        make_card(conn, customer_code="GHOST")


def test_resolve_prefers_customer_then_latest_then_newest(conn: sqlite3.Connection) -> None:
    seed_customer(conn)
    make_card(conn, name="Default old", effective_from="2025-01-01")
    make_card(conn, name="Default new", effective_from="2026-01-01")
    assert (
        billing.resolve_rate_card(conn, customer_code="ACME", on_date="2026-03-01")["name"]
        == "Default new"
    )
    make_card(conn, name="ACME 2025", customer_code="ACME", effective_from="2025-06-01")
    # Customer scope beats a newer default card.
    assert (
        billing.resolve_rate_card(conn, customer_code="ACME", on_date="2026-03-01")["name"]
        == "ACME 2025"
    )
    make_card(conn, name="ACME 2026 A", customer_code="ACME", effective_from="2026-01-01")
    make_card(conn, name="ACME 2026 B", customer_code="ACME", effective_from="2026-01-01")
    # Same scope and date: most recently created wins.
    assert (
        billing.resolve_rate_card(conn, customer_code="ACME", on_date="2026-03-01")["name"]
        == "ACME 2026 B"
    )


def test_resolve_respects_effective_window_and_active(conn: sqlite3.Connection) -> None:
    seed_customer(conn)
    card = make_card(conn, effective_from="2026-01-01", effective_to="2026-01-31")
    with pytest.raises(StateError, match="no active rate card"):
        billing.resolve_rate_card(conn, customer_code="ACME", on_date="2026-02-01")
    billing.deactivate_rate_card(conn, card["id"])
    with pytest.raises(StateError, match="no active rate card"):
        billing.resolve_rate_card(conn, customer_code="ACME", on_date="2026-01-15")
    with pytest.raises(StateError, match="already inactive"):
        billing.deactivate_rate_card(conn, card["id"])


def test_list_rate_cards_filters(conn: sqlite3.Connection) -> None:
    seed_customer(conn)
    make_card(conn, name="Default")
    make_card(conn, name="ACME card", customer_code="ACME")
    assert [c["name"] for c in billing.list_rate_cards(conn, default_only=True)] == ["Default"]
    assert [c["name"] for c in billing.list_rate_cards(conn, customer_code="ACME")] == ["ACME card"]
    assert len(billing.list_rate_cards(conn, active_only=True)) == 2


# -- accrual ---------------------------------------------------------


def test_storage_accrual_end_of_day_convention(conn: sqlite3.Connection) -> None:
    seed_january_activity(conn)
    accrual = billing.storage_accrual(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    # Pick decrements on Jan 11; the ship row the same day is excluded
    # so the same 40 units are not subtracted twice: Jan 1-10 at 100,
    # Jan 11-31 at 60, unit-days 1000 + 21*60 = 2260.
    assert accrual["unit_days"] == 2260
    assert accrual["lots"][0]["opening_units"] == 0
    assert accrual["lots"][0]["closing_units"] == 60


def test_storage_accrual_opening_balance_and_neutral_kinds(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 50, "2025-12-20")
    # A move and a quarantine transfer each write a -qty/+qty pair.
    seed_movement(conn, lot_id, "move", -50, "2026-01-05")
    seed_movement(conn, lot_id, "move", 50, "2026-01-05")
    seed_movement(conn, lot_id, "damage", -5, "2026-01-06")
    seed_movement(conn, lot_id, "damage", 5, "2026-01-06")
    seed_movement(conn, lot_id, "adjust", -10, "2026-01-11")
    accrual = billing.storage_accrual(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    # Jan 1-10 at 50 = 500; Jan 11-31 at 40 = 840.
    assert accrual["unit_days"] == 1340
    assert accrual["lots"][0]["opening_units"] == 50
    assert accrual["lots"][0]["closing_units"] == 40


def test_storage_accrual_never_negative(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 10, "2026-01-01")
    seed_movement(conn, lot_id, "dispose", -25, "2026-01-02")
    seed_movement(conn, lot_id, "receive", 5, "2026-01-04")
    accrual = billing.storage_accrual(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-05"
    )
    # Jan 1: 10, Jan 2-3: clamped 0, Jan 4-5: 5 each.
    assert accrual["unit_days"] == 20


def test_accrual_period_validation(conn: sqlite3.Connection) -> None:
    seed_customer(conn)
    with pytest.raises(ValidationError, match="before period start"):
        billing.storage_accrual(
            conn, customer_code="ACME", period_start="2026-02-01", period_end="2026-01-01"
        )
    with pytest.raises(NotFoundError):
        billing.storage_accrual(
            conn, customer_code="GHOST", period_start="2026-01-01", period_end="2026-01-31"
        )


def test_handling_quantities(conn: sqlite3.Connection) -> None:
    customer_id = seed_january_activity(conn)
    seed_order(conn, customer_id, "ORD-2", "2026-02-02")
    seed_order(conn, customer_id, "ORD-3", "2026-01-20", status="cancelled")
    handling = billing.handling_quantities(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert handling["receiving_units"] == 100
    assert handling["picking_units"] == 40
    assert handling["shipped_orders"] == 1


# -- preview ---------------------------------------------------------


def test_preview_charges_math_and_minimum(conn: sqlite3.Connection) -> None:
    seed_january_activity(conn)
    make_card(conn, min_charge_cents=100000)
    preview = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    kinds = {line["kind"]: line for line in preview["lines"]}
    assert kinds["storage"]["amount_cents"] == 2260 * 10
    assert kinds["receiving"]["amount_cents"] == 100 * 50
    assert kinds["picking"]["amount_cents"] == 40 * 30
    assert kinds["shipping"]["amount_cents"] == 500
    raw_subtotal = 22600 + 5000 + 1200 + 500
    assert kinds["minimum"]["amount_cents"] == 100000 - raw_subtotal
    assert preview["subtotal_cents"] == 100000
    assert preview["tax_cents"] == 10000
    assert preview["total_cents"] == 110000


def test_preview_idle_period_prices_zero_without_minimum(conn: sqlite3.Connection) -> None:
    seed_customer(conn)
    make_card(conn, min_charge_cents=5000)
    preview = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert preview["lines"] == []
    assert preview["total_cents"] == 0


def test_preview_rate_resolved_at_period_start(conn: sqlite3.Connection) -> None:
    seed_january_activity(conn)
    make_card(conn, name="January card", effective_from="2026-01-01", storage_cents_per_unit_day=10)
    make_card(
        conn, name="Mid-January card", effective_from="2026-01-15", storage_cents_per_unit_day=99
    )
    preview = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert preview["rate_card_name"] == "January card"


def test_preview_explicit_card_guards(conn: sqlite3.Connection) -> None:
    seed_customer(conn)
    seed_customer(conn, "BETA")
    beta_card = make_card(conn, customer_code="BETA")
    with pytest.raises(ValidationError, match="belongs to customer BETA"):
        billing.preview_charges(
            conn,
            customer_code="ACME",
            period_start="2026-01-01",
            period_end="2026-01-31",
            rate_card_id=beta_card["id"],
        )
    billing.deactivate_rate_card(conn, beta_card["id"])
    with pytest.raises(StateError, match="inactive"):
        billing.preview_charges(
            conn,
            customer_code="BETA",
            period_start="2026-01-01",
            period_end="2026-01-31",
            rate_card_id=beta_card["id"],
        )


# -- invoices --------------------------------------------------------
