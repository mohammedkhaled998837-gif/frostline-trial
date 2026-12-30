"""Service tests for customer returns (RMA lifecycle and guards)."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from frostline import db as db_module
from frostline import returns, returns_inspection, returns_reports
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.inventory_queries import verify_inventory
from frostline.returns_schema import apply_returns_schema, require_returns_schema
from helpers import seed_chamber, seed_customer, seed_location, seed_order, seed_product

EXPIRY = "2027-06-01"


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_returns_schema(conn)
    chamber = seed_chamber(conn, "FZ-01", kind="freezer")
    seed_location(conn, chamber, "Q-01", kind="quarantine")
    seed_location(conn, chamber, "A-01-1", kind="pallet")
    customer = seed_customer(conn, "ACME")
    seed_product(conn, customer, "SKU-1", temp_class="frozen")
    seed_product(conn, customer, "SKU-2", temp_class="frozen")
    return conn


def authorize(conn: sqlite3.Connection, qty: int = 10, **kwargs: Any) -> dict[str, Any]:
    return returns.authorize_return(
        conn,
        customer_code="ACME",
        lines=[{"sku": "SKU-1", "qty": qty, "unit_value_cents": 1250}],
        reason="damaged in transit",
        **kwargs,
    )


def shipped_order(conn: sqlite3.Connection, qty: int = 10, reference: str = "ORD-1") -> None:
    customer = conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()
    product = conn.execute("SELECT id FROM products WHERE sku = 'SKU-1'").fetchone()
    order_id = seed_order(conn, int(customer["id"]), reference, status="shipped")
    conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, ?, ?, ?)",
        (order_id, product["id"], qty, qty, qty),
    )
    conn.commit()


def test_full_lifecycle_restock_quarantine_dispose(warehouse: sqlite3.Connection) -> None:
    rma = authorize(warehouse, restock_fee_bp=1000)
    assert rma["number"].startswith("RMA-")
    assert rma["status"] == "authorized"
    number = rma["number"]

    received = returns.receive_return(warehouse, number, sku="SKU-1", qty=10, location_code="Q-01")
    assert received["status"] == "received"
    line = received["lines"][0]
    assert line["lot_code"] == f"{number}-L{line['id']}"
    lot = warehouse.execute(
        "SELECT status FROM lots WHERE lot_code = ?", (line["lot_code"],)
    ).fetchone()
    assert lot["status"] == "quarantine"

    inspected = returns_inspection.inspect_return(
        warehouse,
        number,
        sku="SKU-1",
        disposition="restock",
        qty=6,
        expiry_date=EXPIRY,
        to_location_code="A-01-1",
    )
    assert inspected["status"] == "received"  # 4 still awaiting inspection
    assert inspected["lines"][0]["restock_lot_code"].endswith("-RST")
    rst = warehouse.execute(
        "SELECT status, expiry_date FROM lots WHERE lot_code = ?",
        (inspected["lines"][0]["restock_lot_code"],),
    ).fetchone()
    assert (rst["status"], rst["expiry_date"]) == ("available", EXPIRY)
    # 6 x 1250 = 7500 less 10% restocking fee.
    assert inspected["suggested_credit_cents"] == 6750

    returns_inspection.inspect_return(
        warehouse,
        number,
        sku="SKU-1",
        disposition="quarantine",
        qty=3,
        reason="suspect temperature abuse",
    )
    done = returns_inspection.inspect_return(
        warehouse,
        number,
        sku="SKU-1",
        disposition="dispose",
        qty=1,
        reason="crushed case",
    )
    assert done["status"] == "inspected"
    assert done["awaiting_inspection_qty"] == 0

    closed = returns_inspection.close_return(warehouse, number)
    assert closed["status"] == "closed"
    assert closed["suggested_credit_cents"] == 6750
    assert verify_inventory(warehouse)["ok"]
    events = warehouse.execute(
        "SELECT disposition, status, qty_units FROM damage_events"
    ).fetchall()
    assert [(e["disposition"], e["status"], e["qty_units"]) for e in events] == [
        ("dispose", "resolved", 1)
    ]
    actions = [
        row["action"]
        for row in warehouse.execute(
            "SELECT action FROM audit_log WHERE entity = 'return_authorization' ORDER BY id"
        )
    ]
    assert actions == [
        "return.authorize",
        "return.receive",
        "return.inspect",
        "return.inspect",
        "return.inspect",
        "return.close",
    ]


def test_partial_receive_and_close_with_shortfall(warehouse: sqlite3.Connection) -> None:
    number = authorize(warehouse)["number"]
    returns.receive_return(warehouse, number, sku="SKU-1", qty=4, location_code="Q-01")
    with pytest.raises(StateError, match="awaiting inspection"):
        returns_inspection.close_return(warehouse, number)
    returns_inspection.inspect_return(
        warehouse,
        number,
        sku="SKU-1",
        disposition="restock",
        qty=4,
        expiry_date=EXPIRY,
        to_location_code="A-01-1",
    )
    closed = returns_inspection.close_return(warehouse, number, note="rest never arrived")
    assert closed["status"] == "closed"
    assert closed["outstanding_qty"] == 6
    assert verify_inventory(warehouse)["ok"]


def test_over_receive_and_over_disposition_refused(warehouse: sqlite3.Connection) -> None:
    number = authorize(warehouse, qty=5)["number"]
    with pytest.raises(ConflictError, match="over-receive"):
        returns.receive_return(warehouse, number, sku="SKU-1", qty=6, location_code="Q-01")
    returns.receive_return(warehouse, number, sku="SKU-1", qty=5, location_code="Q-01")
    with pytest.raises(ConflictError, match="awaiting inspection"):
        returns_inspection.inspect_return(
            warehouse, number, sku="SKU-1", disposition="dispose", qty=6, reason="bad"
        )
    with pytest.raises(ConflictError, match="over-receive"):
        returns.receive_return(warehouse, number, sku="SKU-1", qty=1, location_code="Q-01")


def test_receive_requires_quarantine_location(warehouse: sqlite3.Connection) -> None:
    number = authorize(warehouse)["number"]
    with pytest.raises(ValidationError, match="quarantine location"):
        returns.receive_return(warehouse, number, sku="SKU-1", qty=1, location_code="A-01-1")


def test_inspect_before_receive_refused(warehouse: sqlite3.Connection) -> None:
    number = authorize(warehouse)["number"]
    with pytest.raises(StateError, match="cannot inspect"):
        returns_inspection.inspect_return(
            warehouse, number, sku="SKU-1", disposition="dispose", qty=1, reason="bad"
        )


def test_restock_requires_future_expiry(warehouse: sqlite3.Connection) -> None:
    number = authorize(warehouse)["number"]
    returns.receive_return(warehouse, number, sku="SKU-1", qty=2, location_code="Q-01")
    with pytest.raises(ValidationError, match="expiry_date"):
        returns_inspection.inspect_return(
            warehouse, number, sku="SKU-1", disposition="restock", qty=1
        )
    with pytest.raises(ValidationError, match="not in the future"):
        returns_inspection.inspect_return(
            warehouse,
            number,
            sku="SKU-1",
            disposition="restock",
            qty=1,
            expiry_date="2020-01-01",
        )
    with pytest.raises(ValidationError, match="reason is required"):
        returns_inspection.inspect_return(
            warehouse, number, sku="SKU-1", disposition="dispose", qty=1
        )


def test_restock_in_place_and_expiry_conflict(warehouse: sqlite3.Connection) -> None:
    number = authorize(warehouse)["number"]
    returns.receive_return(warehouse, number, sku="SKU-1", qty=4, location_code="Q-01")
    result = returns_inspection.inspect_return(
        warehouse, number, sku="SKU-1", disposition="restock", qty=2, expiry_date=EXPIRY
    )
    assert result["lines"][0]["restocked_qty"] == 2
    with pytest.raises(ConflictError, match="one lot, one date"):
        returns_inspection.inspect_return(
            warehouse,
            number,
            sku="SKU-1",
            disposition="restock",
            qty=1,
            expiry_date="2027-07-01",
        )
    assert verify_inventory(warehouse)["ok"]


def test_order_linkage_guards(warehouse: sqlite3.Connection) -> None:
    shipped_order(warehouse, qty=10)
    rma = authorize(warehouse, qty=7, order_reference="ORD-1")
    assert rma["order_reference"] == "ORD-1"
    with pytest.raises(ConflictError, match="exceed"):
        authorize(warehouse, qty=4, order_reference="ORD-1")
    authorize(warehouse, qty=3, order_reference="ORD-1")
    with pytest.raises(ConflictError, match="not shipped"):
        returns.authorize_return(
            warehouse,
            customer_code="ACME",
            lines=[{"sku": "SKU-2", "qty": 1}],
            reason="x",
            order_reference="ORD-1",
        )
    with pytest.raises(NotFoundError):
        authorize(warehouse, qty=1, order_reference="ORD-404")


def test_unshipped_and_foreign_order_refused(warehouse: sqlite3.Connection) -> None:
    customer = warehouse.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()
    seed_order(warehouse, int(customer["id"]), "ORD-DRAFT", status="confirmed")
    with pytest.raises(StateError, match="only shipped"):
        authorize(warehouse, qty=1, order_reference="ORD-DRAFT")
    other = seed_customer(warehouse, "BETA")
    seed_order(warehouse, other, "ORD-BETA", status="shipped")
    with pytest.raises(ConflictError, match="another customer"):
        authorize(warehouse, qty=1, order_reference="ORD-BETA")


def test_closed_customer_and_validation(warehouse: sqlite3.Connection) -> None:
    seed_customer(warehouse, "GONE", status="closed")
    with pytest.raises(StateError, match="closed"):
        returns.authorize_return(
            warehouse,
            customer_code="GONE",
            lines=[{"sku": "SKU-1", "qty": 1}],
            reason="x",
        )
    with pytest.raises(ValidationError, match="at least one line"):
        returns.authorize_return(warehouse, customer_code="ACME", lines=[], reason="x")
    with pytest.raises(ValidationError, match="duplicate"):
        returns.authorize_return(
            warehouse,
            customer_code="ACME",
            lines=[{"sku": "SKU-1", "qty": 1}, {"sku": "SKU-1", "qty": 2}],
            reason="x",
        )
    with pytest.raises(ValidationError, match="restock_fee_bp"):
        authorize(warehouse, restock_fee_bp=10001)


def test_cancel_rules(warehouse: sqlite3.Connection) -> None:
    number = authorize(warehouse)["number"]
    cancelled = returns_inspection.cancel_return(warehouse, number, reason="customer kept goods")
    assert cancelled["status"] == "cancelled"
    with pytest.raises(StateError, match="cannot cancel"):
        returns_inspection.cancel_return(warehouse, number)
    other = authorize(warehouse)["number"]
    returns.receive_return(warehouse, other, sku="SKU-1", qty=1, location_code="Q-01")
    with pytest.raises(StateError, match="cannot cancel"):
        returns_inspection.cancel_return(warehouse, other)


def seed_credit_note(conn: sqlite3.Connection, customer_code: str, number: str) -> None:
    customer = conn.execute("SELECT id FROM customers WHERE code = ?", (customer_code,)).fetchone()
    cursor = conn.execute(
        "INSERT INTO invoices (customer_id, number, status, created_at) "
        "VALUES (?, ?, 'issued', '2026-12-01T00:00:00Z')",
        (customer["id"], f"INV-{number}"),
    )
    conn.execute(
        "INSERT INTO credit_notes (customer_id, invoice_id, number, amount_cents, "
        "reason, issued_at, created_at) VALUES (?, ?, ?, 6750, 'return', "
        "'2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z')",
        (customer["id"], int(cursor.lastrowid or 0), number),
    )
    conn.commit()


def test_credit_note_linkage(warehouse: sqlite3.Connection) -> None:
    number = authorize(warehouse, qty=2)["number"]
    returns.receive_return(warehouse, number, sku="SKU-1", qty=2, location_code="Q-01")
    returns_inspection.inspect_return(
        warehouse,
        number,
        sku="SKU-1",
        disposition="restock",
        qty=2,
        expiry_date=EXPIRY,
        to_location_code="A-01-1",
    )
    with pytest.raises(NotFoundError):
        returns_inspection.record_credit_note(warehouse, number, credit_note_number="CN-404")
    seed_customer(warehouse, "BETA")
    seed_credit_note(warehouse, "BETA", "CN-BETA")
    with pytest.raises(ConflictError, match="another customer"):
        returns_inspection.record_credit_note(warehouse, number, credit_note_number="CN-BETA")
    seed_credit_note(warehouse, "ACME", "CN-1")
    closed = returns_inspection.close_return(warehouse, number, credit_note_number="CN-1")
    assert closed["credit_note_number"] == "CN-1"
    with pytest.raises(ConflictError, match="already records"):
        returns_inspection.record_credit_note(warehouse, number, credit_note_number="CN-1")


def test_list_and_reports(warehouse: sqlite3.Connection) -> None:
    first = authorize(warehouse, qty=4)["number"]
    returns.receive_return(warehouse, first, sku="SKU-1", qty=4, location_code="Q-01")
    returns_inspection.inspect_return(
        warehouse,
        first,
        sku="SKU-1",
        disposition="restock",
        qty=3,
        expiry_date=EXPIRY,
        to_location_code="A-01-1",
    )
    returns_inspection.inspect_return(
        warehouse, first, sku="SKU-1", disposition="dispose", qty=1, reason="bad"
    )
    returns_inspection.close_return(warehouse, first)
    second = authorize(warehouse, qty=2)["number"]
    returns.receive_return(warehouse, second, sku="SKU-1", qty=1, location_code="Q-01")

    listed = returns.list_returns(warehouse, customer_code="ACME")
    assert [row["number"] for row in listed] == [second, first]
    assert [row["number"] for row in returns.list_returns(warehouse, status="closed")] == [first]

    aging = returns_reports.open_returns_aging(warehouse)
    assert aging["open_count"] == 1
    assert aging["buckets"]["days_0_7"] == 1
    assert aging["awaiting_inspection_qty"] == 1
    assert aging["outstanding_qty"] == 1

    today = returns.get_return(warehouse, first)["closed_at"][:10]
    summary = returns_reports.disposition_summary(warehouse, start=today, end=today)
    assert summary["closed_count"] == 1
    assert summary["restocked_qty"] == 3
    assert summary["disposed_qty"] == 1
    assert summary["suggested_credit_cents"] == 3750
    assert summary["by_customer"][0]["customer_code"] == "ACME"
    with pytest.raises(ValidationError, match="before start"):
        returns_reports.disposition_summary(warehouse, start=today, end="2020-01-01")


def test_aging_buckets_and_customer_filter(warehouse: sqlite3.Connection) -> None:
    old = authorize(warehouse, qty=1)["number"]
    warehouse.execute(
        "UPDATE return_authorizations SET authorized_at = '2026-08-01T00:00:00Z' WHERE number = ?",
        (old,),
    )
    warehouse.commit()
    aging = returns_reports.open_returns_aging(warehouse, as_of="2026-12-26", customer_code="ACME")
    assert aging["buckets"]["days_90_plus"] == 1
    assert aging["returns"][0]["age_days"] == 147
    empty = returns_reports.open_returns_aging(warehouse, customer_code="BETA")
    assert empty["open_count"] == 0
    summary = returns_reports.disposition_summary(
        warehouse, start="2026-12-01", end="2026-12-26", customer_code="BETA"
    )
    assert summary["closed_count"] == 0


def test_inspection_guards_and_credit_record_path(
    warehouse: sqlite3.Connection,
) -> None:
    number = authorize(warehouse, qty=3)["number"]
    returns.receive_return(warehouse, number, sku="SKU-1", qty=3, location_code="Q-01")
    with pytest.raises(ValidationError, match="expiry_date only applies"):
        returns_inspection.inspect_return(
            warehouse,
            number,
            sku="SKU-1",
            disposition="dispose",
            qty=1,
            reason="bad",
            expiry_date=EXPIRY,
        )
    with pytest.raises(ValidationError, match="to_location_code only applies"):
        returns_inspection.inspect_return(
            warehouse,
            number,
            sku="SKU-1",
            disposition="quarantine",
            qty=1,
            reason="suspect",
            to_location_code="A-01-1",
        )
    with pytest.raises(ValidationError, match="pallet, shelf, or bulk"):
        returns_inspection.inspect_return(
            warehouse,
            number,
            sku="SKU-1",
            disposition="restock",
            qty=1,
            expiry_date=EXPIRY,
            to_location_code="Q-01",
        )
    # Stock moved out from under the RMA: disposition must refuse, not invent.
    warehouse.execute("UPDATE stock SET qty_units = 1")
    warehouse.commit()
    with pytest.raises(StateError, match="unreserved units"):
        returns_inspection.inspect_return(
            warehouse, number, sku="SKU-1", disposition="dispose", qty=3, reason="bad"
        )
    warehouse.execute("UPDATE stock SET qty_units = 3")
    warehouse.commit()
    returns_inspection.inspect_return(
        warehouse,
        number,
        sku="SKU-1",
        disposition="restock",
        qty=3,
        expiry_date=EXPIRY,
        to_location_code="A-01-1",
    )
    seed_credit_note(warehouse, "ACME", "CN-9")
    recorded = returns_inspection.record_credit_note(warehouse, number, credit_note_number="CN-9")
    assert recorded["credit_note_number"] == "CN-9"
    with pytest.raises(ConflictError, match="already records"):
        returns_inspection.close_return(warehouse, number, credit_note_number="CN-9")
    assert returns_inspection.close_return(warehouse, number)["status"] == "closed"
    assert verify_inventory(warehouse)["ok"]


def test_schema_guard_and_idempotent_apply(conn: sqlite3.Connection) -> None:
    apply_returns_schema(conn)
    apply_returns_schema(conn)  # second apply is a no-op
    require_returns_schema(conn)
    conn.execute("DROP TABLE return_lines")
    conn.execute("DROP TABLE return_authorizations")
    conn.commit()
    with pytest.raises(DatabaseError, match="returns tables are missing"):
        require_returns_schema(conn)
    with pytest.raises(DatabaseError, match="returns tables are missing"):
        returns.list_returns(conn)
    conn.execute("CREATE TABLE return_authorizations (id INTEGER PRIMARY KEY)")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_returns_schema(conn)


def _race(db_path: Path, actions: list[Callable[[sqlite3.Connection], Any]]) -> list[Any]:
    barrier = threading.Barrier(len(actions))
    outcomes: list[Any] = [None] * len(actions)

    def run(index: int, action: Callable[[sqlite3.Connection], Any]) -> None:
        connection = db_module.connect(db_path)
        try:
            barrier.wait(timeout=10)
            outcomes[index] = action(connection)
        except BaseException as exc:  # asserted by the caller
            outcomes[index] = exc
        finally:
            connection.close()

    threads = [
        threading.Thread(target=run, args=(index, action)) for index, action in enumerate(actions)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert all(not thread.is_alive() for thread in threads)
    return outcomes


def _sync_at_transaction(monkeypatch: pytest.MonkeyPatch, parties: int = 2) -> None:
    real_transaction = db_module.transaction
    barrier = threading.Barrier(parties)
    lock = threading.Lock()
    entries = 0

    @contextmanager
    def synced(connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
        nonlocal entries
        with lock:
            entries += 1
            mine = entries
        if mine <= parties:
            barrier.wait(timeout=10)
        with real_transaction(connection) as active:
            yield active

    monkeypatch.setattr(db_module, "transaction", synced)


def _file_warehouse(db_path: Path) -> str:
    conn = db_module.connect(db_path)
    apply_returns_schema(conn)
    chamber = seed_chamber(conn, "FZ-01", kind="freezer")
    seed_location(conn, chamber, "Q-01", kind="quarantine")
    customer = seed_customer(conn, "ACME")
    seed_product(conn, customer, "SKU-1", temp_class="frozen")
    shipped_order(conn, qty=10)
    number = authorize(conn, qty=10, order_reference="ORD-1")["number"]
    conn.close()
    return number


def test_concurrent_authorize_cannot_exceed_shipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "warehouse.db"
    conn = db_module.connect(db_path)
    apply_returns_schema(conn)
    customer = seed_customer(conn, "ACME")
    seed_product(conn, customer, "SKU-1", temp_class="frozen")
    shipped_order(conn, qty=10)
    conn.close()
    _sync_at_transaction(monkeypatch)
    outcomes = _race(
        db_path,
        [
            lambda c: authorize(c, qty=8, order_reference="ORD-1"),
            lambda c: authorize(c, qty=8, order_reference="ORD-1"),
        ],
    )
    successes = [o for o in outcomes if isinstance(o, dict)]
    failures = [o for o in outcomes if isinstance(o, ConflictError)]
    assert len(successes) == 1
    assert len(failures) == 1


def test_concurrent_receive_cannot_over_receive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "warehouse.db"
    number = _file_warehouse(db_path)
    _sync_at_transaction(monkeypatch)
    outcomes = _race(
        db_path,
        [
            lambda c: returns.receive_return(c, number, sku="SKU-1", qty=10, location_code="Q-01"),
            lambda c: returns.receive_return(c, number, sku="SKU-1", qty=10, location_code="Q-01"),
        ],
    )
    successes = [o for o in outcomes if isinstance(o, dict)]
    failures = [o for o in outcomes if isinstance(o, ConflictError)]
    assert len(successes) == 1
    assert len(failures) == 1
    conn = db_module.connect(db_path)
    try:
        assert returns.get_return(conn, number)["received_qty"] == 10
        assert verify_inventory(conn)["ok"]
    finally:
        conn.close()
