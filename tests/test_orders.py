"""Outbound orders: FEFO confirmation, picking, shipping, cancellation."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from frostline import orders, orders_fulfilment, orders_reports
from frostline.errors import (
    ConflictError,
    InsufficientStockError,
    NotFoundError,
    StateError,
    ValidationError,
)

TS = "2026-12-01T08:00:00Z"
AS_OF = date(2026, 12, 26)


def seed_warehouse(conn: sqlite3.Connection) -> None:
    """Two chambers, three locations, one customer, two products."""
    conn.execute(
        "INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES (1, 'FZ-01', 'Freezer 1', 'freezer', "
        "-25000, -18000, -21000, ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES (2, 'CH-01', 'Chiller 1', 'chiller', "
        "0, 5000, 2000, ?)",
        (TS,),
    )
    for loc_id, chamber_id, code, aisle, rack, level in (
        (1, 1, "FZ-A01-1", "A", "01", "1"),
        (2, 1, "FZ-A02-1", "A", "02", "1"),
        (3, 2, "CH-B01-1", "B", "01", "1"),
    ):
        conn.execute(
            "INSERT INTO locations (id, chamber_id, code, aisle, rack, level, "
            "capacity_units, created_at) VALUES (?, ?, ?, ?, ?, ?, 1000, ?)",
            (loc_id, chamber_id, code, aisle, rack, level, TS),
        )
    conn.execute(
        "INSERT INTO customers (id, code, name, credit_limit_cents, created_at) "
        "VALUES (1, 'ACME', 'Acme Foods', 0, ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO products (id, customer_id, sku, name, unit, created_at) "
        "VALUES (1, 1, 'PEAS-1KG', 'Frozen peas 1kg', 'case', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO products (id, customer_id, sku, name, unit, temp_class, created_at) "
        "VALUES (2, 1, 'MILK-1L', 'Milk 1L', 'crate', 'chilled', ?)",
        (TS,),
    )
    conn.commit()


def add_lot(
    conn: sqlite3.Connection,
    *,
    lot_id: int,
    product_id: int = 1,
    lot_code: str,
    expiry: str,
    location_id: int = 1,
    qty: int,
    status: str = "available",
    received_at: str = TS,
) -> None:
    conn.execute(
        "INSERT INTO lots (id, product_id, lot_code, expiry_date, received_at, "
        "status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (lot_id, product_id, lot_code, expiry, received_at, status, TS),
    )
    conn.execute(
        "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, "
        "updated_at) VALUES (?, ?, ?, 0, ?)",
        (lot_id, location_id, qty, TS),
    )
    conn.commit()


def stock_row(conn: sqlite3.Connection, lot_id: int, location_id: int = 1) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM stock WHERE lot_id = ? AND location_id = ?", (lot_id, location_id)
    ).fetchone()
    assert row is not None
    return row


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    seed_warehouse(conn)
    return conn


# --------------------------------------------------------------------------
# Creation
# --------------------------------------------------------------------------


def test_create_order_merges_duplicate_lines(warehouse: sqlite3.Connection) -> None:
    detail = orders.create_order(
        warehouse,
        customer_code="acme",
        reference="ord-1001",
        requested_ship_at="2026-12-28",
        lines=[("PEAS-1KG", 10), ("peas-1kg", 5), ("MILK-1L", 3)],
    )
    assert detail["reference"] == "ORD-1001"
    assert detail["status"] == "draft"
    assert detail["requested_ship_at"] == "2026-12-28T00:00:00Z"
    by_sku = {line["sku"]: line for line in detail["lines"]}
    assert by_sku["PEAS-1KG"]["qty_ordered"] == 15
    assert by_sku["MILK-1L"]["qty_ordered"] == 3
    assert detail["qty_ordered"] == 18


def test_create_order_rejects_duplicate_reference(warehouse: sqlite3.Connection) -> None:
    orders.create_order(warehouse, customer_code="ACME", reference="ORD-1")
    with pytest.raises(ConflictError, match="already exists"):
        orders.create_order(warehouse, customer_code="ACME", reference="ord-1")


def test_create_order_unknown_customer_and_product(warehouse: sqlite3.Connection) -> None:
    with pytest.raises(NotFoundError):
        orders.create_order(warehouse, customer_code="NOPE", reference="ORD-1")
    with pytest.raises(NotFoundError):
        orders.create_order(warehouse, customer_code="ACME", reference="ORD-1", lines=[("NOPE", 1)])
    with pytest.raises(ValidationError):
        orders.create_order(
            warehouse, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 0)]
        )


def test_closed_customer_gets_no_orders_suspended_may_draft(
    warehouse: sqlite3.Connection,
) -> None:
    warehouse.execute("UPDATE customers SET status = 'suspended' WHERE id = 1")
    warehouse.commit()
    detail = orders.create_order(
        warehouse, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 1)]
    )
    assert detail["status"] == "draft"
    with pytest.raises(StateError, match="suspended"):
        orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    warehouse.execute("UPDATE customers SET status = 'closed' WHERE id = 1")
    warehouse.commit()
    with pytest.raises(StateError, match="closed"):
        orders.create_order(warehouse, customer_code="ACME", reference="ORD-2")


def test_add_line_only_on_draft_and_merges(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=1, lot_code="L1", expiry="2027-06-01", qty=50)
    orders.create_order(
        warehouse, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 10)]
    )
    detail = orders.add_line(warehouse, reference="ORD-1", sku="PEAS-1KG", qty=5)
    assert detail["lines"][0]["qty_ordered"] == 15
    orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    with pytest.raises(StateError, match="confirmed"):
        orders.add_line(warehouse, reference="ORD-1", sku="MILK-1L", qty=1)


def test_update_order_scheduling_fields(warehouse: sqlite3.Connection) -> None:
    orders.create_order(warehouse, customer_code="ACME", reference="ORD-1")
    detail = orders.update_order(warehouse, reference="ORD-1", priority=5, carrier="ColdTruck")
    assert detail["priority"] == 5
    assert detail["carrier"] == "ColdTruck"
    with pytest.raises(ValidationError, match="nothing to update"):
        orders.update_order(warehouse, reference="ORD-1")


# --------------------------------------------------------------------------
# Confirmation / FEFO
# --------------------------------------------------------------------------


def test_confirm_allocates_fefo_across_lots_and_locations(
    warehouse: sqlite3.Connection,
) -> None:
    add_lot(warehouse, lot_id=1, lot_code="LATE", expiry="2027-09-01", qty=40)
    add_lot(warehouse, lot_id=2, lot_code="EARLY", expiry="2027-02-01", location_id=2, qty=25)
    add_lot(warehouse, lot_id=3, lot_code="NOEXP", expiry="", qty=100)
    orders.create_order(
        warehouse, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 50)]
    )
    detail = orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    assert detail["status"] == "confirmed"
    allocations = detail["lines"][0]["allocations"]
    assert [(a["lot_code"], a["qty_units"]) for a in allocations] == [
        ("EARLY", 25),
        ("LATE", 25),
    ]
    assert stock_row(warehouse, 2, 2)["reserved_units"] == 25
    assert stock_row(warehouse, 1)["reserved_units"] == 25
    assert stock_row(warehouse, 3)["reserved_units"] == 0
    assert detail["lines"][0]["qty_short"] == 0


def test_confirm_skips_unavailable_lots(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=1, lot_code="QUAR", expiry="2027-01-15", qty=30, status="quarantine")
    add_lot(warehouse, lot_id=2, lot_code="OLD", expiry="2026-12-20", qty=30)
    add_lot(warehouse, lot_id=3, lot_code="GOOD", expiry="2027-03-01", qty=30)
    orders.create_order(
        warehouse, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 20)]
    )
    detail = orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    allocations = detail["lines"][0]["allocations"]
    assert [(a["lot_code"], a["qty_units"]) for a in allocations] == [("GOOD", 20)]


def test_confirm_all_or_nothing_rolls_back(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=1, lot_code="L1", expiry="2027-06-01", qty=10)
    add_lot(
        warehouse,
        lot_id=2,
        product_id=2,
        lot_code="M1",
        expiry="2027-01-10",
        location_id=3,
        qty=2,
    )
    orders.create_order(
        warehouse,
        customer_code="ACME",
        reference="ORD-1",
        lines=[("PEAS-1KG", 10), ("MILK-1L", 5)],
    )
    with pytest.raises(InsufficientStockError) as excinfo:
        orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    assert excinfo.value.requested == 5
    assert excinfo.value.available == 2
    assert "MILK-1L" in str(excinfo.value)
    # Nothing from the failed confirm survives.
    assert orders.get_order(warehouse, "ORD-1")["status"] == "draft"
    assert stock_row(warehouse, 1)["reserved_units"] == 0
    count = warehouse.execute("SELECT COUNT(*) AS n FROM allocations").fetchone()
    assert count["n"] == 0


def test_confirm_respects_existing_reservations(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=1, lot_code="L1", expiry="2027-06-01", qty=30)
    orders.create_order(
        warehouse, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 20)]
    )
    orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    orders.create_order(
        warehouse, customer_code="ACME", reference="ORD-2", lines=[("PEAS-1KG", 15)]
    )
    with pytest.raises(InsufficientStockError) as excinfo:
        orders.confirm_order(warehouse, "ORD-2", as_of=AS_OF)
    assert excinfo.value.available == 10


def test_confirm_partial_reports_shortfalls(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=1, lot_code="L1", expiry="2027-06-01", qty=12)
    orders.create_order(
        warehouse,
        customer_code="ACME",
        reference="ORD-1",
        lines=[("PEAS-1KG", 20), ("MILK-1L", 4)],
    )
    detail = orders.confirm_partial(warehouse, "ORD-1", as_of=AS_OF)
    assert detail["status"] == "confirmed"
    assert detail["shortfalls"] == [
        {"sku": "PEAS-1KG", "qty_ordered": 20, "qty_allocated": 12, "qty_short": 8},
        {"sku": "MILK-1L", "qty_ordered": 4, "qty_allocated": 0, "qty_short": 4},
    ]
    assert stock_row(warehouse, 1)["reserved_units"] == 12


def test_confirm_requires_lines_and_draft(warehouse: sqlite3.Connection) -> None:
    orders.create_order(warehouse, customer_code="ACME", reference="ORD-1")
    with pytest.raises(StateError, match="no lines"):
        orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    add_lot(warehouse, lot_id=1, lot_code="L1", expiry="2027-06-01", qty=5)
    orders.add_line(warehouse, reference="ORD-1", sku="PEAS-1KG", qty=5)
    orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    with pytest.raises(StateError, match="confirmed"):
        orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)


def test_credit_guard_blocks_and_override_is_audited(
    warehouse: sqlite3.Connection,
) -> None:
    warehouse.execute("UPDATE customers SET credit_limit_cents = 10000 WHERE id = 1")
    warehouse.execute(
        "INSERT INTO invoices (customer_id, number, status, total_cents, paid_cents, "
        "created_at) VALUES (1, 'INV-1', 'overdue', 15000, 2000, ?)",
        (TS,),
    )
    warehouse.execute(
        "INSERT INTO invoices (customer_id, number, status, total_cents, paid_cents, "
        "created_at) VALUES (1, 'INV-2', 'draft', 99900, 0, ?)",
        (TS,),
    )
    warehouse.commit()
    assert orders.unpaid_balance_cents(warehouse, 1) == 13000
    add_lot(warehouse, lot_id=1, lot_code="L1", expiry="2027-06-01", qty=5)
    orders.create_order(warehouse, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 5)])
    with pytest.raises(ConflictError, match="credit limit"):
        orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    detail = orders.confirm_order(
        warehouse, "ORD-1", as_of=AS_OF, override_credit=True, actor="sam"
    )
    assert detail["credit_override"] is True
    entry = warehouse.execute("SELECT * FROM audit_log WHERE action = 'order.confirm'").fetchone()
    assert entry["actor"] == "sam"
    assert '"credit_override":true' in entry["detail"]


# --------------------------------------------------------------------------
# Picking, packing, shipping
# --------------------------------------------------------------------------


def confirmed_order(conn: sqlite3.Connection, qty: int = 20) -> dict:
    add_lot(conn, lot_id=1, lot_code="L1", expiry="2027-06-01", qty=50)
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", qty)])
    return orders.confirm_order(conn, "ORD-1", as_of=AS_OF)


def test_pick_list_walk_order(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=1, lot_code="EARLY", expiry="2027-02-01", location_id=2, qty=10)
    add_lot(warehouse, lot_id=2, lot_code="LATE", expiry="2027-09-01", location_id=1, qty=10)
    orders.create_order(
        warehouse, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 20)]
    )
    orders.confirm_order(warehouse, "ORD-1", as_of=AS_OF)
    rows = orders_fulfilment.pick_list(warehouse, "ORD-1")
    # Walk order by rack, not FEFO order: rack 01 before rack 02.
    assert [row["location_code"] for row in rows] == ["FZ-A01-1", "FZ-A02-1"]


def test_partial_pick_splits_allocation_and_moves_stock(
    warehouse: sqlite3.Connection,
) -> None:
    detail = confirmed_order(warehouse, qty=20)
    allocation_id = detail["lines"][0]["allocations"][0]["id"]
    detail = orders_fulfilment.pick_allocation(
        warehouse, "ORD-1", allocation_id=allocation_id, qty=8
    )
    assert detail["status"] == "picking"
    assert detail["qty_picked"] == 8
    row = stock_row(warehouse, 1)
    assert (row["qty_units"], row["reserved_units"]) == (42, 12)
    statuses = sorted((a["status"], a["qty_units"]) for a in detail["lines"][0]["allocations"])
    assert statuses == [("picked", 8), ("reserved", 12)]
    movement = warehouse.execute("SELECT * FROM movements WHERE kind = 'pick'").fetchone()
    assert movement["qty_units"] == -8
    assert movement["from_location_id"] == 1
    with pytest.raises(ValidationError, match="only 12 reserved"):
        orders_fulfilment.pick_allocation(warehouse, "ORD-1", allocation_id=allocation_id, qty=13)


def test_short_pick_writes_off_missing_units(warehouse: sqlite3.Connection) -> None:
    detail = confirmed_order(warehouse, qty=20)
    allocation_id = detail["lines"][0]["allocations"][0]["id"]
    detail = orders_fulfilment.report_short_pick(
        warehouse,
        "ORD-1",
        allocation_id=allocation_id,
        picked_qty=14,
        reason="6 cases crushed",
    )
    line = detail["lines"][0]
    assert line["qty_picked"] == 14
    assert line["qty_reserved"] == 0
    assert line["qty_short"] == 6
    row = stock_row(warehouse, 1)
    assert (row["qty_units"], row["reserved_units"]) == (30, 0)
    kinds = [r["kind"] for r in warehouse.execute("SELECT kind FROM movements ORDER BY id")]
    assert kinds == ["pick", "adjust"]


def test_pack_ship_deliver_happy_path(warehouse: sqlite3.Connection) -> None:
    detail = confirmed_order(warehouse, qty=20)
    allocation_id = detail["lines"][0]["allocations"][0]["id"]
    with pytest.raises(StateError, match="reserved units unpicked"):
        orders_fulfilment.pack_order(warehouse, "ORD-1")
    orders_fulfilment.pick_allocation(warehouse, "ORD-1", allocation_id=allocation_id)
    detail = orders_fulfilment.pack_order(warehouse, "ORD-1")
    assert detail["status"] == "packed"
    detail = orders_fulfilment.ship_order(
        warehouse,
        "ORD-1",
        carrier="ColdTruck",
        tracking="TRK-9",
        shipped_at="2026-12-27T06:00:00Z",
    )
    assert detail["status"] == "shipped"
    assert detail["qty_shipped"] == 20
    assert detail["shipped_pct"] == 100.0
    ship = warehouse.execute("SELECT * FROM movements WHERE kind = 'ship'").fetchone()
    assert ship["qty_units"] == -20
    assert ship["from_location_id"] is None
    detail = orders_fulfilment.deliver_order(warehouse, "ORD-1")
    assert detail["status"] == "delivered"
    with pytest.raises(StateError):
        orders_fulfilment.deliver_order(warehouse, "ORD-1")


def test_pack_short_close_needs_flag_and_note(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=1, lot_code="L1", expiry="2027-06-01", qty=12)
    orders.create_order(
        warehouse, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 20)]
    )
    detail = orders.confirm_partial(warehouse, "ORD-1", as_of=AS_OF)
    allocation_id = detail["lines"][0]["allocations"][0]["id"]
    orders_fulfilment.pick_allocation(warehouse, "ORD-1", allocation_id=allocation_id)
    with pytest.raises(StateError, match="short 8"):
        orders_fulfilment.pack_order(warehouse, "ORD-1")
    with pytest.raises(ValidationError, match="needs a note"):
        orders_fulfilment.pack_order(warehouse, "ORD-1", allow_short=True)
    detail = orders_fulfilment.pack_order(
        warehouse, "ORD-1", allow_short=True, note="customer accepted 12"
    )
    assert detail["status"] == "packed"
    assert "short-closed: customer accepted 12" in detail["note"]


def test_ship_requires_packed(warehouse: sqlite3.Connection) -> None:
    confirmed_order(warehouse)
    with pytest.raises(StateError, match="confirmed"):
        orders_fulfilment.ship_order(warehouse, "ORD-1")


# --------------------------------------------------------------------------
# Cancellation
# --------------------------------------------------------------------------


def test_cancel_confirmed_releases_reservations(warehouse: sqlite3.Connection) -> None:
    confirmed_order(warehouse, qty=20)
    detail = orders_fulfilment.cancel_order(warehouse, "ORD-1", reason="customer changed mind")
    assert detail["status"] == "cancelled"
    assert detail["released_units"] == 20
    assert detail["returned_units"] == 0
    row = stock_row(warehouse, 1)
    assert (row["qty_units"], row["reserved_units"]) == (50, 0)


def test_cancel_picking_returns_picked_units(warehouse: sqlite3.Connection) -> None:
    detail = confirmed_order(warehouse, qty=20)
    allocation_id = detail["lines"][0]["allocations"][0]["id"]
    orders_fulfilment.pick_allocation(warehouse, "ORD-1", allocation_id=allocation_id, qty=8)
    detail = orders_fulfilment.cancel_order(warehouse, "ORD-1")
    assert detail["released_units"] == 12
    assert detail["returned_units"] == 8
    assert detail["qty_picked"] == 0
    row = stock_row(warehouse, 1)
    assert (row["qty_units"], row["reserved_units"]) == (50, 0)
    kinds = [r["kind"] for r in warehouse.execute("SELECT kind FROM movements ORDER BY id")]
    assert kinds == ["pick", "return"]


def test_cancel_packed_or_shipped_rejected(warehouse: sqlite3.Connection) -> None:
    detail = confirmed_order(warehouse, qty=5)
    allocation_id = detail["lines"][0]["allocations"][0]["id"]
    orders_fulfilment.pick_allocation(warehouse, "ORD-1", allocation_id=allocation_id)
    orders_fulfilment.pack_order(warehouse, "ORD-1")
    with pytest.raises(StateError, match="packed"):
        orders_fulfilment.cancel_order(warehouse, "ORD-1")


# --------------------------------------------------------------------------
# Queries and reports
# --------------------------------------------------------------------------


def test_list_orders_priority_and_filters(warehouse: sqlite3.Connection) -> None:
    orders.create_order(
        warehouse,
        customer_code="ACME",
        reference="ORD-LOW",
        priority=1,
        requested_ship_at="2026-12-27",
    )
    orders.create_order(
        warehouse,
        customer_code="ACME",
        reference="ORD-HIGH",
        priority=9,
        requested_ship_at="2026-12-30",
    )
    orders.create_order(warehouse, customer_code="ACME", reference="ORD-NODATE")
    rows = orders_reports.list_orders(warehouse)
    assert [row["reference"] for row in rows] == ["ORD-HIGH", "ORD-LOW", "ORD-NODATE"]
    rows = orders_reports.list_orders(warehouse, status="draft", ship_to="2026-12-28")
    assert [row["reference"] for row in rows] == ["ORD-LOW"]
    with pytest.raises(ValidationError):
        orders_reports.list_orders(warehouse, status="lost")


def test_overdue_orders(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=1, lot_code="L1", expiry="2027-06-01", qty=50)
    orders.create_order(
        warehouse,
        customer_code="ACME",
        reference="ORD-LATE",
        requested_ship_at="2026-12-25T06:00:00Z",
        lines=[("PEAS-1KG", 5)],
    )
    orders.confirm_order(warehouse, "ORD-LATE", as_of=AS_OF)
    orders.create_order(
        warehouse,
        customer_code="ACME",
        reference="ORD-ONTIME",
        requested_ship_at="2026-12-30",
        lines=[("PEAS-1KG", 5)],
    )
    orders.confirm_order(warehouse, "ORD-ONTIME", as_of=AS_OF)
    orders.create_order(
        warehouse,
        customer_code="ACME",
        reference="ORD-DRAFT",
        requested_ship_at="2026-12-20",
        lines=[("PEAS-1KG", 5)],
    )
    rows = orders_reports.overdue_orders(warehouse, as_of="2026-12-26T18:00:00Z")
    assert [row["reference"] for row in rows] == ["ORD-LATE"]
    assert rows[0]["hours_overdue"] == 36.0


def test_fill_rate(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=1, lot_code="L1", expiry="2027-06-01", qty=12)
    orders.create_order(
        warehouse, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 20)]
    )
    detail = orders.confirm_partial(warehouse, "ORD-1", as_of=AS_OF)
    allocation_id = detail["lines"][0]["allocations"][0]["id"]
    orders_fulfilment.pick_allocation(warehouse, "ORD-1", allocation_id=allocation_id)
    orders_fulfilment.pack_order(warehouse, "ORD-1", allow_short=True, note="accepted short")
    orders_fulfilment.ship_order(warehouse, "ORD-1", shipped_at="2026-12-27T06:00:00Z")
    rows = orders_reports.fill_rate(warehouse, period_start="2026-12-01", period_end="2026-12-31")
    assert rows == [
        {
            "customer_code": "ACME",
            "customer_name": "Acme Foods",
            "order_count": 1,
            "qty_ordered": 20,
            "qty_shipped": 12,
            "qty_short": 8,
            "fill_rate_pct": 60.0,
        }
    ]
    rows = orders_reports.fill_rate(warehouse, customer_code="ACME", period_start="2027-01-01")
    assert rows[0]["fill_rate_pct"] is None
    assert rows[0]["order_count"] == 0
