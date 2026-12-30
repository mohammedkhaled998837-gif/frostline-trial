"""Service tests for pallet types, the movement ledger, and reports."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import pallets, pallets_reports
from frostline.errors import (
    ConflictError,
    DatabaseError,
    InsufficientStockError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.pallets_schema import apply_pallets_schema
from helpers import seed_customer


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_pallets_schema(conn)
    seed_customer(conn, "ACME")
    seed_customer(conn, "BETA")
    seed_customer(conn, "GONE", status="closed")
    seed_customer(conn, "HELD", status="suspended")
    yield conn


def make_type(conn: sqlite3.Connection, code: str = "EUR", **kwargs: object) -> dict:
    defaults: dict[str, object] = {"name": "EUR exchange pallet", "deposit_cents": 1250}
    defaults.update(kwargs)
    return pallets.create_pallet_type(conn, code=code, **defaults)  # type: ignore[arg-type]


def move(conn: sqlite3.Connection, kind: str, qty: int, **kwargs: object) -> dict:
    return pallets.record_movement(conn, "EUR", kind=kind, qty=qty, **kwargs)  # type: ignore[arg-type]


def stocked(conn: sqlite3.Connection, qty: int = 100) -> None:
    make_type(conn)
    move(conn, "received_in", qty, occurred_at="2026-11-01T08:00:00Z")


def test_create_type_defaults_and_duplicate(pconn: sqlite3.Connection) -> None:
    record = make_type(pconn)
    assert record["code"] == "EUR"
    assert record["exchangeable"] is True
    assert record["deposit_cents"] == 1250
    assert record["deposit"] == "USD 12.50"
    assert record["status"] == "active"
    with pytest.raises(ConflictError):
        make_type(pconn)
    with pytest.raises(NotFoundError):
        pallets.get_pallet_type(pconn, "CHEP")


def test_non_exchangeable_type_cannot_carry_deposit(pconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="non-exchangeable"):
        make_type(pconn, "ONE-WAY", exchangeable=False, deposit_cents=100)
    record = make_type(pconn, "ONE-WAY", name="Disposable", exchangeable=False, deposit_cents=0)
    assert record["exchangeable"] is False


def test_ship_and_return_move_stock_and_balance(pconn: sqlite3.Connection) -> None:
    stocked(pconn)
    shipped = move(
        pconn,
        "shipped_out",
        40,
        customer_code="ACME",
        reference_kind="order",
        reference_code="ORD-1001",
        occurred_at="2026-11-02T08:00:00Z",
    )
    assert shipped["stock_on_hand"] == 60
    assert shipped["customer_balance"] == 40
    assert shipped["reference_code"] == "ORD-1001"
    returned = move(pconn, "returned", 35, customer_code="acme")
    assert returned["stock_on_hand"] == 95
    assert returned["customer_balance"] == 5
    rows = pallets_reports.customer_balance(pconn, "ACME")
    assert rows == [
        {
            "customer_code": "ACME",
            "pallet_type_code": "EUR",
            "balance": 5,
            "owed_by": "customer",
            "deposit_cents": 1250,
            "liability_cents": 6250,
            "liability": "USD 62.50",
        }
    ]


def test_ship_more_than_stock_is_refused(pconn: sqlite3.Connection) -> None:
    stocked(pconn, 10)
    with pytest.raises(InsufficientStockError) as caught:
        move(pconn, "shipped_out", 11, customer_code="ACME")
    assert caught.value.available == 10
    assert pallets_reports.stock_on_hand(pconn, "EUR")["stock_on_hand"] == 10


def test_ship_and_return_must_name_customer(pconn: sqlite3.Connection) -> None:
    stocked(pconn)
    with pytest.raises(ValidationError, match="must name the customer"):
        move(pconn, "shipped_out", 1)
    with pytest.raises(ValidationError, match="must name the customer"):
        move(pconn, "returned", 1)


def test_over_return_makes_warehouse_owe_customer(pconn: sqlite3.Connection) -> None:
    stocked(pconn, 10)
    move(pconn, "shipped_out", 10, customer_code="ACME")
    returned = move(pconn, "returned", 14, customer_code="ACME")
    assert returned["customer_balance"] == -4
    assert returned["stock_on_hand"] == 14
    row = pallets_reports.customer_balance(pconn, "ACME")[0]
    assert row["owed_by"] == "warehouse"
    assert row["liability_cents"] == -5000


def test_received_in_from_customer_is_credit(pconn: sqlite3.Connection) -> None:
    make_type(pconn)
    received = move(
        pconn,
        "received_in",
        20,
        customer_code="BETA",
        reference_kind="receipt",
        reference_code="RCV-3001",
    )
    assert received["stock_on_hand"] == 20
    assert received["customer_balance"] == -20


def test_warehouse_damage_repair_and_loss(pconn: sqlite3.Connection) -> None:
    stocked(pconn, 50)
    damaged = move(pconn, "damaged", 6, reason="forklift tine damage")
    assert damaged["stock_on_hand"] == 44
    assert damaged["repair_pool"] == 6
    repaired = move(pconn, "repaired", 4)
    assert repaired["stock_on_hand"] == 48
    assert repaired["repair_pool"] == 2
    with pytest.raises(StateError, match="awaiting repair"):
        move(pconn, "repaired", 3)
    lost = move(pconn, "lost", 2, reason="not found at stocktake")
    assert lost["stock_on_hand"] == 46
    with pytest.raises(InsufficientStockError):
        move(pconn, "damaged", 47, reason="fire")


def test_write_off_needs_reason(pconn: sqlite3.Connection) -> None:
    stocked(pconn)
    with pytest.raises(ValidationError, match="needs a reason"):
        move(pconn, "damaged", 1)
    with pytest.raises(ValidationError, match="needs a reason"):
        move(pconn, "lost", 1, customer_code="ACME")


def test_customer_write_off_reduces_balance_not_stock(pconn: sqlite3.Connection) -> None:
    stocked(pconn)
    move(pconn, "shipped_out", 30, customer_code="ACME")
    written = move(pconn, "lost", 5, customer_code="ACME", reason="carrier lost the load")
    assert written["stock_on_hand"] == 70
    assert written["customer_balance"] == 25
    with pytest.raises(StateError, match="cannot write off"):
        move(pconn, "damaged", 26, customer_code="ACME", reason="crushed at customer site")


def test_non_exchangeable_stock_only(pconn: sqlite3.Connection) -> None:
    make_type(pconn, "ONE-WAY", name="Disposable", exchangeable=False, deposit_cents=0)
    pallets.record_movement(pconn, "ONE-WAY", kind="received_in", qty=500)
    shipped = pallets.record_movement(pconn, "ONE-WAY", kind="shipped_out", qty=200)
    assert shipped["stock_on_hand"] == 300
    assert "customer_balance" not in shipped
    with pytest.raises(ValidationError, match="never names a customer"):
        pallets.record_movement(pconn, "ONE-WAY", kind="shipped_out", qty=1, customer_code="ACME")
    with pytest.raises(ValidationError, match="does not apply"):
        pallets.record_movement(pconn, "ONE-WAY", kind="returned", qty=1, customer_code="ACME")
    assert pallets_reports.balance_report(pconn) == []


def test_closed_and_suspended_customers(pconn: sqlite3.Connection) -> None:
    stocked(pconn)
    with pytest.raises(StateError, match="closed"):
        move(pconn, "shipped_out", 1, customer_code="GONE")
    with pytest.raises(StateError, match="closed"):
        move(pconn, "returned", 1, customer_code="GONE")
    with pytest.raises(StateError, match="suspended"):
        move(pconn, "shipped_out", 1, customer_code="HELD")
    returned = move(pconn, "returned", 3, customer_code="HELD")
    assert returned["customer_balance"] == -3


def test_retired_type_refuses_movements_but_keeps_balance(
    pconn: sqlite3.Connection,
) -> None:
    stocked(pconn)
    move(pconn, "shipped_out", 10, customer_code="ACME")
    retired = pallets.retire_pallet_type(pconn, "EUR")
    assert retired["status"] == "retired"
    with pytest.raises(StateError, match="already retired"):
        pallets.retire_pallet_type(pconn, "EUR")
    with pytest.raises(StateError, match="retired"):
        move(pconn, "returned", 10, customer_code="ACME")
    assert pallets_reports.customer_balance(pconn, "ACME")[0]["balance"] == 10
    assert pallets_reports.deposit_liability(pconn)["owed_by_customers_cents"] == 12500


def test_deposit_update_revalues_liability(pconn: sqlite3.Connection) -> None:
    stocked(pconn)
    move(pconn, "shipped_out", 10, customer_code="ACME")
    assert pallets_reports.deposit_liability(pconn)["net_liability_cents"] == 12500
    updated = pallets.update_pallet_type(pconn, "EUR", deposit_cents=1500)
    assert updated["deposit"] == "USD 15.00"
    assert pallets_reports.deposit_liability(pconn)["net_liability_cents"] == 15000
    with pytest.raises(ValidationError, match="nothing to update"):
        pallets.update_pallet_type(pconn, "EUR")


def test_liability_gross_both_ways(pconn: sqlite3.Connection) -> None:
    stocked(pconn, 100)
    move(pconn, "shipped_out", 40, customer_code="ACME")
    move(pconn, "received_in", 10, customer_code="BETA")
    report = pallets_reports.deposit_liability(pconn)
    assert report["owed_by_customers_cents"] == 40 * 1250
    assert report["owed_to_customers_cents"] == 10 * 1250
    assert report["net_liability_cents"] == 30 * 1250
    by_code = {entry["customer_code"]: entry for entry in report["customers"]}
    assert by_code["ACME"]["pallets_owed_by_customer"] == 40
    assert by_code["BETA"]["pallets_owed_to_customer"] == 10
    assert by_code["BETA"]["liability_cents"] == -12500


def test_aging_fifo_oldest_first(pconn: sqlite3.Connection) -> None:
    make_type(pconn)
    move(pconn, "received_in", 100, occurred_at="2026-09-01T08:00:00Z")
    move(pconn, "shipped_out", 10, customer_code="ACME", occurred_at="2026-09-15T08:00:00Z")
    move(pconn, "shipped_out", 10, customer_code="ACME", occurred_at="2026-11-20T08:00:00Z")
    move(pconn, "returned", 12, customer_code="ACME", occurred_at="2026-12-01T08:00:00Z")
    report = pallets_reports.aging_report(pconn, as_of="2026-12-26")
    assert report["total_outstanding"] == 8
    row = report["rows"][0]
    assert row["oldest_shipped_on"] == "2026-11-20"
    assert row["oldest_age_days"] == 36
    assert row["days_31_60"] == 8
    assert row["days_90_plus"] == 0
    assert row["lots"] == [{"shipped_on": "2026-11-20", "qty_outstanding": 8, "age_days": 36}]


def test_aging_as_of_ignores_later_movements_and_refuses_future(
    pconn: sqlite3.Connection,
) -> None:
    stocked(pconn)
    move(pconn, "shipped_out", 10, customer_code="ACME", occurred_at="2026-11-10T08:00:00Z")
    move(pconn, "returned", 10, customer_code="ACME", occurred_at="2026-12-20T08:00:00Z")
    earlier = pallets_reports.aging_report(pconn, as_of="2026-11-30")
    assert earlier["total_outstanding"] == 10
    later = pallets_reports.aging_report(pconn, as_of="2026-12-26")
    assert later["rows"] == []
    with pytest.raises(ValidationError, match="in the future"):
        pallets_reports.aging_report(pconn, as_of="2999-01-01")


def test_aging_excess_credit_reported(pconn: sqlite3.Connection) -> None:
    stocked(pconn, 10)
    move(pconn, "shipped_out", 10, customer_code="ACME", occurred_at="2026-11-05T08:00:00Z")
    move(pconn, "returned", 13, customer_code="ACME", occurred_at="2026-11-06T08:00:00Z")
    row = pallets_reports.aging_report(pconn, as_of="2026-12-26")["rows"][0]
    assert row["outstanding"] == 0
    assert row["excess_credit"] == 3
    assert row["liability_cents"] == -3750


def test_verify_clean_ledger(pconn: sqlite3.Connection) -> None:
    stocked(pconn)
    move(pconn, "shipped_out", 40, customer_code="ACME")
    move(pconn, "returned", 15, customer_code="ACME")
    move(pconn, "damaged", 3, reason="split boards")
    move(pconn, "repaired", 2)
    report = pallets_reports.verify_pallets(pconn)
    assert report["ok"] is True
    assert report["violations"] == []
    assert report["types_checked"] == 1
    assert report["movements_checked"] == 5
    assert report["types"][0]["stock_on_hand"] == 100 - 40 + 15 - 3 + 2
    assert report["types"][0]["repair_pool"] == 1


def test_verify_catches_backdated_shipment(pconn: sqlite3.Connection) -> None:
    make_type(pconn)
    move(pconn, "received_in", 10, occurred_at="2026-12-10T08:00:00Z")
    # Backdated exchange note: today's stock covers it, history does not.
    move(pconn, "shipped_out", 10, customer_code="ACME", occurred_at="2026-12-05T08:00:00Z")
    report = pallets_reports.verify_pallets(pconn)
    assert report["ok"] is False
    assert len(report["violations"]) == 1
    assert "only 0 on hand" in report["violations"][0]["problem"]


def test_verify_catches_direct_database_edits(pconn: sqlite3.Connection) -> None:
    make_type(pconn, "ONE-WAY", name="Disposable", exchangeable=False, deposit_cents=0)
    type_id = pconn.execute("SELECT id FROM pallet_types WHERE code = 'ONE-WAY'").fetchone()[0]
    customer_id = pconn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()[0]
    pconn.execute(
        "INSERT INTO pallet_movements (pallet_type_id, kind, qty, customer_id, "
        "occurred_at, created_at) VALUES (?, 'returned', 5, ?, "
        "'2026-12-01T08:00:00Z', '2026-12-01T08:00:00Z')",
        (type_id, customer_id),
    )
    pconn.commit()
    report = pallets_reports.verify_pallets(pconn)
    assert report["ok"] is False
    problems = [violation["problem"] for violation in report["violations"]]
    assert any("non-exchangeable" in problem for problem in problems)


def test_reference_must_be_paired_and_typed(pconn: sqlite3.Connection) -> None:
    stocked(pconn)
    with pytest.raises(ValidationError, match="given together"):
        move(pconn, "shipped_out", 1, customer_code="ACME", reference_kind="order")
    with pytest.raises(ValidationError, match="reference kind"):
        move(
            pconn,
            "shipped_out",
            1,
            customer_code="ACME",
            reference_kind="invoice",
            reference_code="INV-1",
        )


def test_movement_input_validation(pconn: sqlite3.Connection) -> None:
    stocked(pconn)
    with pytest.raises(ValidationError, match="quantity"):
        move(pconn, "received_in", 0)
    with pytest.raises(ValidationError, match="quantity"):
        move(pconn, "received_in", True)
    with pytest.raises(ValidationError, match="movement kind"):
        move(pconn, "teleported", 1)
    with pytest.raises(ValidationError, match="timezone"):
        move(pconn, "received_in", 1, occurred_at="2026-12-01T08:00:00")
    with pytest.raises(ValidationError, match="future"):
        move(pconn, "received_in", 1, occurred_at="2999-01-01T08:00:00Z")


def test_list_movements_filters(pconn: sqlite3.Connection) -> None:
    stocked(pconn)
    move(pconn, "shipped_out", 5, customer_code="ACME")
    move(pconn, "shipped_out", 7, customer_code="BETA")
    move(pconn, "returned", 2, customer_code="ACME")
    assert len(pallets.list_movements(pconn)) == 4
    acme = pallets.list_movements(pconn, customer_code="ACME")
    assert [row["kind"] for row in acme] == ["returned", "shipped_out"]
    shipped = pallets.list_movements(pconn, kind="shipped_out")
    assert {row["customer_code"] for row in shipped} == {"ACME", "BETA"}


def test_audit_trail_recorded(pconn: sqlite3.Connection) -> None:
    stocked(pconn, 10)
    move(pconn, "shipped_out", 4, customer_code="ACME", actor="dock-lead")
    rows = pconn.execute(
        "SELECT action, actor FROM audit_log WHERE entity = 'pallet_movement' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in rows] == ["pallet.received_in", "pallet.shipped_out"]
    assert rows[-1]["actor"] == "dock-lead"


def test_missing_schema_is_typed_error(pconn: sqlite3.Connection) -> None:
    # Simulate a pre-migration database even after the builder wires
    # the migration into fresh databases.
    pconn.execute("DROP TABLE pallet_movements")
    pconn.execute("DROP TABLE pallet_types")
    pconn.commit()
    with pytest.raises(DatabaseError, match="pallet tables are missing"):
        pallets.list_pallet_types(pconn)
    with pytest.raises(DatabaseError, match="pallet tables are missing"):
        pallets_reports.verify_pallets(pconn)
    apply_pallets_schema(pconn)
    apply_pallets_schema(pconn)  # idempotent
    assert pallets.list_pallet_types(pconn) == []


def test_partial_schema_is_typed_error(pconn: sqlite3.Connection) -> None:
    pconn.execute("DROP TABLE pallet_movements")
    pconn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_pallets_schema(pconn)
