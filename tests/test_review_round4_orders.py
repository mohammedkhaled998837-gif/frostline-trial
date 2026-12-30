"""Round-4 adversarial review: order and receiving races.

Uses the shared harness in ``review_round4_helpers``: two writers
rendezvous at transaction entry, exactly one may win, and the loser
must get a typed Frostline error with stored state intact.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import orders, orders_fulfilment, orders_shipping, receiving
from frostline.errors import FrostlineError, StateError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)
from review_round4_helpers import assert_one_winner, query, race, sync_at_transaction


def order_db(tmp_path: Path, *, stock_qty: int = 50, order_qty: int = 20) -> tuple[Path, int]:
    """File DB with one confirmed order; returns (path, allocation_id)."""
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    chamber = seed_chamber(conn)
    location = seed_location(conn, chamber)
    customer = seed_customer(conn)
    product = seed_product(conn, customer)
    lot = seed_lot(conn, product)
    seed_stock_row(conn, lot_id=lot, location_id=location, qty=stock_qty)
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("SKU-1", order_qty)])
    detail = orders.confirm_order(conn, "ORD-1")
    allocation_id = int(detail["lines"][0]["allocations"][0]["id"])
    conn.close()
    return path, allocation_id


def packed_order_db(tmp_path: Path) -> Path:
    path, allocation_id = order_db(tmp_path)
    conn = db_module.connect(path)
    orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=allocation_id)
    orders_shipping.pack_order(conn, "ORD-1")
    conn.close()
    return path


# -- orders: pick / short-pick ----------------------------------------------


def test_concurrent_full_picks_apply_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, allocation_id = order_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: orders_fulfilment.pick_allocation(
                conn, "ORD-1", allocation_id=allocation_id
            ),
            lambda conn: orders_fulfilment.pick_allocation(
                conn, "ORD-1", allocation_id=allocation_id
            ),
        ],
    )
    assert_one_winner(outcomes, StateError)
    # Stock dropped by the allocation once, not twice; line picked once.
    assert query(path, "SELECT qty_units, reserved_units FROM stock") == [(30, 0)]
    assert query(path, "SELECT qty_picked FROM order_lines") == [(20,)]
    assert query(path, "SELECT COUNT(*) FROM movements WHERE kind = 'pick'") == [(1,)]


def test_concurrent_partial_picks_never_over_pick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, allocation_id = order_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: orders_fulfilment.pick_allocation(
                conn, "ORD-1", allocation_id=allocation_id, qty=15
            ),
            lambda conn: orders_fulfilment.pick_allocation(
                conn, "ORD-1", allocation_id=allocation_id, qty=15
            ),
        ],
    )
    # 15 + 15 > 20 reserved: one pick wins, the other must be refused
    # against the shrunken remainder instead of over-picking.
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], FrostlineError), outcomes
    assert not isinstance(errors[0], sqlite3.Error), outcomes
    assert query(path, "SELECT qty_units, reserved_units FROM stock") == [(35, 5)]
    assert query(path, "SELECT qty_picked FROM order_lines") == [(15,)]


def test_concurrent_short_picks_write_off_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, allocation_id = order_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: orders_fulfilment.report_short_pick(
                conn, "ORD-1", allocation_id=allocation_id, picked_qty=0, reason="missing"
            ),
            lambda conn: orders_fulfilment.report_short_pick(
                conn, "ORD-1", allocation_id=allocation_id, picked_qty=0, reason="missing"
            ),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert query(path, "SELECT qty_units, reserved_units FROM stock") == [(30, 0)]
    assert query(path, "SELECT COUNT(*) FROM movements WHERE kind = 'adjust'") == [(1,)]


def test_pick_racing_cancel_never_resurrects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, allocation_id = order_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: orders_fulfilment.pick_allocation(
                conn, "ORD-1", allocation_id=allocation_id
            ),
            lambda conn: orders_shipping.cancel_order(conn, "ORD-1"),
        ],
    )
    # Either the pick lands first (cancel then returns the units) or
    # the cancel lands first (pick is refused). A cancelled order must
    # never end up picking, and stock must be whole either way.
    status = query(path, "SELECT status FROM orders")[0][0]
    assert status == "cancelled", outcomes
    assert query(path, "SELECT qty_units, reserved_units FROM stock") == [(50, 0)]
    for item in outcomes:
        if isinstance(item, BaseException):
            assert isinstance(item, FrostlineError), outcomes
            assert not isinstance(item, sqlite3.Error), outcomes


def test_concurrent_start_picking_one_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _allocation_id = order_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: orders_fulfilment.start_picking(conn, "ORD-1"),
            lambda conn: orders_fulfilment.start_picking(conn, "ORD-1"),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert query(path, "SELECT status FROM orders") == [("picking",)]
    assert query(path, "SELECT COUNT(*) FROM audit_log WHERE action = 'order.start_picking'") == [
        (1,)
    ]


# -- orders: pack / ship / deliver / cancel ----------------------------------


def test_concurrent_pack_one_winner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, allocation_id = order_db(tmp_path)
    conn = db_module.connect(path)
    orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=allocation_id)
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: orders_shipping.pack_order(conn, "ORD-1"),
            lambda conn: orders_shipping.pack_order(conn, "ORD-1"),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert query(path, "SELECT status FROM orders") == [("packed",)]


def test_concurrent_ship_one_winner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = packed_order_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: orders_shipping.ship_order(conn, "ORD-1", carrier="Alpha"),
            lambda conn: orders_shipping.ship_order(conn, "ORD-1", carrier="Beta"),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert query(path, "SELECT status FROM orders") == [("shipped",)]
    assert query(path, "SELECT COUNT(*) FROM movements WHERE kind = 'ship'") == [(1,)]


def test_ship_racing_deliver_never_goes_backwards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = packed_order_db(tmp_path)
    conn = db_module.connect(path)
    orders_shipping.ship_order(conn, "ORD-1")
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: orders_shipping.deliver_order(conn, "ORD-1"),
            lambda conn: orders_shipping.deliver_order(conn, "ORD-1"),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert query(path, "SELECT status FROM orders") == [("delivered",)]


def test_cancel_racing_ship_never_cancels_shipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, allocation_id = order_db(tmp_path)
    conn = db_module.connect(path)
    orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=allocation_id)
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: orders_shipping.pack_order(conn, "ORD-1"),
            lambda conn: orders_shipping.cancel_order(conn, "ORD-1"),
        ],
    )
    # Pack-first: cancel must be refused (packed cannot cancel).
    # Cancel-first: pack must be refused. Never both, never a
    # cancelled order whose units were also packed away.
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], StateError), outcomes
    status = query(path, "SELECT status FROM orders")[0][0]
    assert status in ("packed", "cancelled"), outcomes
    if status == "cancelled":
        assert query(path, "SELECT qty_units, reserved_units FROM stock") == [(50, 0)]
    else:
        assert query(path, "SELECT qty_units, reserved_units FROM stock") == [(30, 0)]


def test_concurrent_cancel_one_winner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, _allocation_id = order_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: orders_shipping.cancel_order(conn, "ORD-1"),
            lambda conn: orders_shipping.cancel_order(conn, "ORD-1"),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert query(path, "SELECT status FROM orders") == [("cancelled",)]
    assert query(path, "SELECT qty_units, reserved_units FROM stock") == [(50, 0)]


# -- receiving: already serialized, pin it ------------------------------------


def test_concurrent_receive_line_never_over_receives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    chamber = seed_chamber(conn)
    seed_location(conn, chamber)
    customer = seed_customer(conn)
    seed_product(conn, customer)
    summary = receiving.create_receipt(
        conn,
        reference="RCV-1",
        customer_code="ACME",
        lines=(
            receiving.ReceiptLineInput(
                sku="SKU-1", expected_qty=40, lot_code="L100", expiry_date="2027-06-01"
            ),
        ),
    )
    line_id = int(summary["lines"][0]["id"])
    receiving.arrive_receipt(conn, reference="RCV-1")
    receiving.start_receiving(conn, reference="RCV-1")
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: receiving.receive_line(
                conn, reference="RCV-1", line_id=line_id, qty=40, location_code="A-01-1"
            ),
            lambda conn: receiving.receive_line(
                conn, reference="RCV-1", line_id=line_id, qty=40, location_code="A-01-1"
            ),
        ],
    )
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], FrostlineError), outcomes
    assert not isinstance(errors[0], sqlite3.Error), outcomes
    assert query(path, "SELECT COALESCE(SUM(qty_units), 0) FROM stock") == [(40,)]


def test_concurrent_complete_receipt_one_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    chamber = seed_chamber(conn)
    seed_location(conn, chamber)
    customer = seed_customer(conn)
    seed_product(conn, customer)
    summary = receiving.create_receipt(
        conn,
        reference="RCV-1",
        customer_code="ACME",
        lines=(
            receiving.ReceiptLineInput(
                sku="SKU-1", expected_qty=40, lot_code="L100", expiry_date="2027-06-01"
            ),
        ),
    )
    line_id = int(summary["lines"][0]["id"])
    receiving.arrive_receipt(conn, reference="RCV-1")
    receiving.start_receiving(conn, reference="RCV-1")
    receiving.receive_line(conn, reference="RCV-1", line_id=line_id, qty=40, location_code="A-01-1")
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: receiving.complete_receipt(conn, reference="RCV-1"),
            lambda conn: receiving.complete_receipt(conn, reference="RCV-1"),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert query(path, "SELECT status FROM receipts") == [("completed",)]
