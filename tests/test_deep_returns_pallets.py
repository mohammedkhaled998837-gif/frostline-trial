"""Seeded-invariant tests for returns dispositions and pallets.

Split from the tempering-billing deep suite: returns disposition
conservation against a running model, and pallet ledger replay
against an independent model, with exact-boundary cases for both.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta

import pytest

from frostline import pallets, pallets_reports, returns, returns_inspection
from frostline.errors import ConflictError, StateError
from frostline.inventory_queries import verify_inventory
from frostline.pallets_schema import apply_pallets_schema
from frostline.returns_schema import apply_returns_schema
from helpers import seed_chamber, seed_customer, seed_location, seed_product

# ------------------------------------------------------- returns invariant


@pytest.fixture()
def returns_conn(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_returns_schema(conn)
    chamber = seed_chamber(conn, "FZ-01", kind="freezer")
    seed_location(conn, chamber, "Q-01", kind="quarantine")
    seed_location(conn, chamber, "A-01-1", kind="pallet")
    customer = seed_customer(conn, "ACME")
    seed_product(conn, customer, "SKU-1", temp_class="frozen")
    return conn


def test_returns_disposition_conservation_seeded(
    returns_conn: sqlite3.Connection,
) -> None:
    rng = random.Random(2026)
    expected = 60
    unit_value = 1250
    fee_bp = 333
    rma = returns.authorize_return(
        returns_conn,
        customer_code="ACME",
        lines=[{"sku": "SKU-1", "qty": expected, "unit_value_cents": unit_value}],
        reason="mixed condition load",
        restock_fee_bp=fee_bp,
    )
    number = str(rma["number"])
    received = 0
    while received < expected:
        chunk = min(rng.randint(1, 15), expected - received)
        returns.receive_return(returns_conn, number, sku="SKU-1", qty=chunk, location_code="Q-01")
        received += chunk
    model = {"restock": 0, "quarantine": 0, "dispose": 0}
    awaiting = expected
    while awaiting > 0:
        disposition = rng.choice(list(model))
        chunk = min(rng.randint(1, 12), awaiting)
        kwargs: dict[str, object] = {"reason": "seeded inspection"}
        if disposition == "restock":
            kwargs = {"expiry_date": "2027-06-01", "to_location_code": "A-01-1"}
        record = returns_inspection.inspect_return(
            returns_conn,
            number,
            sku="SKU-1",
            disposition=disposition,
            qty=chunk,
            **kwargs,  # type: ignore[arg-type]
        )
        model[disposition] += chunk
        awaiting -= chunk
        line = record["lines"][0]
        assert line["restocked_qty"] == model["restock"]
        assert line["quarantined_qty"] == model["quarantine"]
        assert line["disposed_qty"] == model["dispose"]
        assert line["awaiting_inspection_qty"] == awaiting
        assert (
            line["restocked_qty"]
            + line["quarantined_qty"]
            + line["disposed_qty"]
            + line["awaiting_inspection_qty"]
            == line["received_qty"]
            == expected
        )
        value = model["restock"] * unit_value
        fee = (value * fee_bp + 5000) // 10_000  # half-up, as tax_cents
        assert record["suggested_credit_cents"] == value - fee
    final = returns.get_return(returns_conn, number)
    assert final["status"] == "inspected"
    with pytest.raises(StateError, match="no received units"):
        returns_inspection.inspect_return(
            returns_conn, number, sku="SKU-1", disposition="dispose", qty=1, reason="extra"
        )
    closed = returns_inspection.close_return(returns_conn, number)
    assert closed["status"] == "closed"
    assert verify_inventory(returns_conn)["ok"]


def test_returns_over_disposition_boundary(
    returns_conn: sqlite3.Connection,
) -> None:
    rma = returns.authorize_return(
        returns_conn,
        customer_code="ACME",
        lines=[{"sku": "SKU-1", "qty": 5, "unit_value_cents": 100}],
        reason="short load",
    )
    number = str(rma["number"])
    returns.receive_return(returns_conn, number, sku="SKU-1", qty=5, location_code="Q-01")
    with pytest.raises(ConflictError, match="awaiting inspection"):
        returns_inspection.inspect_return(
            returns_conn, number, sku="SKU-1", disposition="dispose", qty=6, reason="all"
        )
    record = returns_inspection.inspect_return(
        returns_conn, number, sku="SKU-1", disposition="dispose", qty=5, reason="all"
    )
    assert record["lines"][0]["disposed_qty"] == 5
    assert record["status"] == "inspected"


# ------------------------------------------------------- pallets invariant


@pytest.fixture()
def pallets_conn(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_pallets_schema(conn)
    seed_customer(conn, "ACME")
    seed_customer(conn, "BETA")
    pallets.create_pallet_type(conn, code="EUR", name="EUR pallet", deposit_cents=1250)
    return conn


def test_pallet_exact_boundaries(pallets_conn: sqlite3.Connection) -> None:
    move = pallets.record_movement
    move(pallets_conn, "EUR", kind="received_in", qty=10, occurred_at="2026-11-01T08:00:00Z")
    shipped = move(
        pallets_conn,
        "EUR",
        kind="shipped_out",
        qty=10,
        customer_code="ACME",
        occurred_at="2026-11-02T08:00:00Z",
    )
    assert shipped["stock_on_hand"] == 0
    # Write off exactly what the customer owes: balance lands on zero.
    written = move(
        pallets_conn,
        "EUR",
        kind="lost",
        qty=10,
        customer_code="ACME",
        reason="customer lost the lot",
        occurred_at="2026-11-03T08:00:00Z",
    )
    assert written["customer_balance"] == 0
    move(pallets_conn, "EUR", kind="received_in", qty=6, occurred_at="2026-11-04T08:00:00Z")
    move(
        pallets_conn,
        "EUR",
        kind="damaged",
        qty=6,
        reason="forklift damage",
        occurred_at="2026-11-05T08:00:00Z",
    )
    repaired = move(pallets_conn, "EUR", kind="repaired", qty=6, occurred_at="2026-11-06T08:00:00Z")
    assert repaired["repair_pool"] == 0
    assert repaired["stock_on_hand"] == 6
    assert pallets_reports.verify_pallets(pallets_conn)["ok"]


class PalletModel:
    """Independent ledger model the seeded run checks the service against."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.stock = 0
        self.pool = 0
        self.balances = {"ACME": 0, "BETA": 0}
        self.step = 0

    def stamp(self) -> str:
        # One movement per day from 2026-10-01, always chronological
        # so the verification replay sees the same order we applied.
        day = date(2026, 10, 1) + timedelta(days=self.step)
        return f"{day.isoformat()}T08:00:00Z"

    def apply(self, kind: str, qty: int, customer: str | None = None) -> None:
        self.step += 1
        reason = "seeded write-off" if kind in ("damaged", "lost") else ""
        pallets.record_movement(
            self.conn,
            "EUR",
            kind=kind,
            qty=qty,
            customer_code=customer,
            reason=reason,
            occurred_at=self.stamp(),
        )
        if kind in ("received_in", "returned", "repaired"):
            self.stock += qty
        if kind == "shipped_out":
            self.stock -= qty
        if kind in ("damaged", "lost") and customer is None:
            self.stock -= qty
            if kind == "damaged":
                self.pool += qty
        if kind == "repaired":
            self.pool -= qty
        if customer is not None:
            delta = qty if kind == "shipped_out" else -qty
            self.balances[customer] += delta

    def check(self) -> None:
        on_hand = pallets_reports.stock_on_hand(self.conn, "EUR")
        assert on_hand["stock_on_hand"] == self.stock
        assert on_hand["repair_pool"] == self.pool
        for code, expected in self.balances.items():
            rows = pallets_reports.customer_balance(self.conn, code)
            assert (rows[0]["balance"] if rows else 0) == expected


def test_pallet_ledger_replay_seeded(pallets_conn: sqlite3.Connection) -> None:
    rng = random.Random(31337)
    model = PalletModel(pallets_conn)
    model.apply("received_in", 80)
    for _ in range(40):
        options = ["received_in", "returned"]
        if model.stock > 0:
            options += ["shipped_out", "damaged", "lost"]
        if model.pool > 0:
            options.append("repaired")
        owed = [code for code, value in model.balances.items() if value > 0]
        if owed:
            options.append("customer_write_off")
        kind = rng.choice(options)
        customer = rng.choice(["ACME", "BETA"])
        if kind == "received_in":
            named = customer if rng.random() < 0.5 else None
            model.apply(kind, rng.randint(1, 20), named)
        elif kind == "returned":
            model.apply(kind, rng.randint(1, 20), customer)
        elif kind == "shipped_out":
            model.apply(kind, rng.randint(1, model.stock), customer)
        elif kind in ("damaged", "lost"):
            model.apply(kind, rng.randint(1, model.stock))
        elif kind == "repaired":
            model.apply(kind, rng.randint(1, model.pool))
        else:
            code = rng.choice(owed)
            model.apply(
                rng.choice(["damaged", "lost"]),
                rng.randint(1, model.balances[code]),
                code,
            )
        model.check()
    verified = pallets_reports.verify_pallets(pallets_conn)
    assert verified["ok"]
    assert verified["movements_checked"] == 41
    liability = pallets_reports.deposit_liability(pallets_conn)
    expected_by = sum(max(0, value) * 1250 for value in model.balances.values())
    expected_to = sum(max(0, -value) * 1250 for value in model.balances.values())
    assert liability["owed_by_customers_cents"] == expected_by
    assert liability["owed_to_customers_cents"] == expected_to
    assert liability["net_liability_cents"] == expected_by - expected_to
