"""Boundary and seeded-invariant tests for lot recall management.

The service suite samples scope, containment, and recovery; these pin
the exact edges: scope criteria combining with AND, inclusive date
boundaries, undated lots, per-exposure recovery caps at equality,
closure write-off accounting across exposures, half-up recovery
rates, snapshot immutability, and aging. Seeded runs replay an
independent recovery model and require agreement after every step.
"""

from __future__ import annotations

import random
import sqlite3

import pytest

from frostline import recall, recall_recovery, recall_reports
from frostline.errors import StateError, ValidationError
from frostline.recall_schema import apply_recall_schema
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_order,
    seed_product,
    seed_stock_row,
)

# Lot layout for ACME/SKU-1:
#   LOT-A expiry 2027-02-01 received 2026-12-01, 70 on hand, 40 shipped
#   LOT-B expiry 2027-05-01 received 2026-12-10, 50 on hand
#   LOT-C expiry (none)     received 2026-12-20, 10 on hand
#   LOT-D expiry 2027-02-01 received 2026-12-20, 10 on hand
#   LOT-E expiry 2027-03-01 received (none),     10 on hand
# Shipments of LOT-A: ORD-1 (ACME) 30, ORD-2 (ACME) 10.


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_recall_schema(conn)
    chamber = seed_chamber(conn, "FZ-01")
    location = seed_location(conn, chamber, "A-01-1")
    customer = seed_customer(conn, "ACME")
    conn.execute(
        "UPDATE customers SET email = 'ops@acme.example', phone = '+1-555' WHERE id = ?",
        (customer,),
    )
    product = seed_product(conn, customer, "SKU-1")
    lots = {
        "LOT-A": seed_lot(
            conn, product, "LOT-A", expiry_date="2027-02-01", received_at="2026-12-01T08:00:00Z"
        ),
        "LOT-B": seed_lot(
            conn, product, "LOT-B", expiry_date="2027-05-01", received_at="2026-12-10T08:00:00Z"
        ),
        "LOT-C": seed_lot(conn, product, "LOT-C", received_at="2026-12-20T08:00:00Z"),
        "LOT-D": seed_lot(
            conn, product, "LOT-D", expiry_date="2027-02-01", received_at="2026-12-20T23:59:59Z"
        ),
        "LOT-E": seed_lot(conn, product, "LOT-E", expiry_date="2027-03-01"),
    }
    for code, qty in (("LOT-A", 70), ("LOT-B", 50), ("LOT-C", 10), ("LOT-D", 10), ("LOT-E", 10)):
        seed_stock_row(conn, lot_id=lots[code], location_id=location, qty=qty)
    ship(
        conn,
        customer_id=customer,
        product_id=product,
        lot_id=lots["LOT-A"],
        location_id=location,
        reference="ORD-1",
        qty=30,
    )
    ship(
        conn,
        customer_id=customer,
        product_id=product,
        lot_id=lots["LOT-A"],
        location_id=location,
        reference="ORD-2",
        qty=10,
    )
    conn.commit()
    return conn


def ship(
    conn: sqlite3.Connection,
    *,
    customer_id: int,
    product_id: int,
    lot_id: int,
    location_id: int,
    reference: str,
    qty: int,
) -> None:
    order = seed_order(conn, customer_id, reference, status="shipped")
    line = conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, ?, ?, ?)",
        (order, product_id, qty, qty, qty),
    ).lastrowid
    conn.execute(
        "INSERT INTO allocations (order_line_id, lot_id, location_id, qty_units, "
        "status, created_at) VALUES (?, ?, ?, ?, 'shipped', '2026-12-20T09:00:00Z')",
        (line, lot_id, location_id, qty),
    )
    conn.commit()


def open_scope(conn: sqlite3.Connection, **kwargs: object) -> dict:
    return recall.open_recall(
        conn,
        customer_code="ACME",
        sku="SKU-1",
        reason="boundary probe",
        **kwargs,  # type: ignore[arg-type]
    )


def lot_codes(opened: dict) -> list[str]:
    return [lot["lot_code"] for lot in opened["lots"]]


def seed_rma(conn: sqlite3.Connection, number: str = "RMA-2026-0003") -> None:
    customer = conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()
    conn.execute(
        "INSERT INTO return_authorizations (number, customer_id, status, reason, "
        "authorized_at, created_at, updated_at) VALUES (?, ?, 'received', 'recall', "
        "'2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z')",
        (number, customer["id"]),
    )
    conn.commit()


def recover(
    conn: sqlite3.Connection,
    number: str,
    *,
    order: str = "ORD-1",
    lot: str = "LOT-A",
    kind: str = "destroyed",
    qty: int,
    reference: str = "",
    reason: str = "accounted",
) -> dict:
    return recall_recovery.record_recovery(
        conn,
        number,
        customer_code="ACME",
        order_reference=order,
        lot_code=lot,
        kind=kind,
        qty=qty,
        reference=reference,
        reason=reason,
    )


# ------------------------------------------------------------------ scope


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        # Expiry bounds are inclusive on both ends.
        ({"expiry_from": "2027-02-01", "expiry_to": "2027-02-01"}, ["LOT-A", "LOT-D"]),
        ({"expiry_from": "2027-02-02"}, ["LOT-B", "LOT-E"]),
        ({"expiry_to": "2027-01-31"}, []),
        # Received bounds compare calendar dates, inclusive; LOT-D
        # arrived at 23:59:59 on the boundary day and still counts.
        ({"received_from": "2026-12-20", "received_to": "2026-12-20"}, ["LOT-C", "LOT-D"]),
        ({"received_to": "2026-12-01"}, ["LOT-A"]),
        # Criteria combine with AND, never OR.
        ({"lot_codes": ["LOT-A", "LOT-B"], "expiry_to": "2027-03-01"}, ["LOT-A"]),
        ({"lot_codes": ["LOT-A", "LOT-D"], "received_from": "2026-12-15"}, ["LOT-D"]),
        ({"expiry_from": "2027-02-01", "received_to": "2026-12-15"}, ["LOT-A", "LOT-B"]),
        # An undated lot is excluded by any expiry bound but reachable
        # by code; a lot with no received stamp likewise.
        ({"expiry_from": "2020-01-01"}, ["LOT-A", "LOT-B", "LOT-D", "LOT-E"]),
        ({"received_from": "2020-01-01"}, ["LOT-A", "LOT-B", "LOT-C", "LOT-D"]),
        ({"lot_codes": ["LOT-C", "LOT-E"]}, ["LOT-C", "LOT-E"]),
    ],
)
def test_scope_criteria_combinations(
    warehouse: sqlite3.Connection, scope: dict, expected: list[str]
) -> None:
    if not expected:
        with pytest.raises(ValidationError, match="matches no lots"):
            open_scope(warehouse, **scope)
    else:
        assert lot_codes(open_scope(warehouse, **scope)) == expected


def test_scope_lot_codes_deduplicated_and_normalized(warehouse: sqlite3.Connection) -> None:
    opened = open_scope(warehouse, lot_codes=["lot-a", "LOT-A", " lot-a "])
    assert lot_codes(opened) == ["LOT-A"]
    assert opened["affected_lot_count"] == 1


def test_scope_isolated_to_the_named_product(warehouse: sqlite3.Connection) -> None:
    # Another customer owns the same SKU and a lot with the same code;
    # neither leaks into ACME's recall.
    other = seed_customer(warehouse, "BETA")
    other_product = seed_product(warehouse, other, "SKU-1")
    seed_lot(warehouse, other_product, "LOT-A", expiry_date="2027-02-01")
    seed_lot(warehouse, other_product, "LOT-Z", expiry_date="2027-02-01")
    opened = open_scope(warehouse)
    assert lot_codes(opened) == ["LOT-A", "LOT-B", "LOT-C", "LOT-D", "LOT-E"]
    with pytest.raises(ValidationError, match="matches no lots"):
        open_scope(warehouse, lot_codes=["LOT-Z"])


def test_snapshot_ignores_later_stock_and_shipments(warehouse: sqlite3.Connection) -> None:
    opened = open_scope(warehouse, lot_codes=["LOT-A"])
    assert opened["shipped_units"] == 40
    # More units ship and on-hand changes after the snapshot.
    customer = int(warehouse.execute("SELECT id FROM customers WHERE code='ACME'").fetchone()[0])
    product = int(warehouse.execute("SELECT id FROM products WHERE sku='SKU-1'").fetchone()[0])
    lot = int(warehouse.execute("SELECT id FROM lots WHERE lot_code='LOT-A'").fetchone()[0])
    location = int(warehouse.execute("SELECT id FROM locations").fetchone()[0])
    ship(
        warehouse,
        customer_id=customer,
        product_id=product,
        lot_id=lot,
        location_id=location,
        reference="ORD-3",
        qty=25,
    )
    warehouse.execute("UPDATE stock SET qty_units = 5 WHERE lot_id = ?", (lot,))
    warehouse.commit()
    again = recall.get_recall(warehouse, opened["number"])
    assert again["shipped_units"] == 40
    assert again["outstanding_units"] == 40
    assert again["lots"][0]["on_hand_units_at_open"] == 70
    assert {e["order_reference"] for e in again["exposures"]} == {"ORD-1", "ORD-2"}


# --------------------------------------------------------------- recovery


def test_recovery_cap_equality_per_exposure(warehouse: sqlite3.Connection) -> None:
    number = open_scope(warehouse, lot_codes=["LOT-A"])["number"]
    # ORD-1 shipped 30: recovering exactly 30 across kinds is fine.
    recover(warehouse, number, qty=29)
    with pytest.raises(ValidationError, match="still outstanding"):
        recover(warehouse, number, qty=2)
    result = recover(warehouse, number, kind="written_off", qty=1)
    exposure = next(e for e in result["exposures"] if e["order_reference"] == "ORD-1")
    assert exposure["outstanding_units"] == 0
    # One more unit against the exhausted exposure is refused...
    with pytest.raises(ValidationError, match="still outstanding"):
        recover(warehouse, number, qty=1)
    # ...while ORD-2's separate 10 units remain recoverable.
    result = recover(warehouse, number, order="ORD-2", qty=10)
    assert result["outstanding_units"] == 0


@pytest.mark.parametrize("qty", [0, -1])
def test_recovery_qty_must_be_positive(warehouse: sqlite3.Connection, qty: int) -> None:
    number = open_scope(warehouse, lot_codes=["LOT-A"])["number"]
    with pytest.raises(ValidationError):
        recover(warehouse, number, qty=qty)
    assert recall.get_recall(warehouse, number)["outstanding_units"] == 40


def test_close_write_off_accounts_each_exposure_exactly(
    warehouse: sqlite3.Connection,
) -> None:
    number = open_scope(warehouse, lot_codes=["LOT-A"])["number"]
    recall.contain_recall(warehouse, number)
    seed_rma(warehouse)
    recover(warehouse, number, kind="returned", qty=12, reference="RMA-2026-0003", reason="")
    # Closing without a write-off reason refuses and writes nothing.
    with pytest.raises(StateError, match="unaccounted"):
        recall_recovery.close_recall(warehouse, number)
    ledger = warehouse.execute("SELECT COUNT(*) AS n FROM recall_recoveries").fetchone()
    assert int(ledger["n"]) == 1  # only the return
    assert recall.get_recall(warehouse, number)["status"] == "contained"

    closed = recall_recovery.close_recall(
        warehouse, number, write_off_reason="balance consumed before notice"
    )
    assert closed["status"] == "closed"
    assert closed["outstanding_units"] == 0
    by_order = {e["order_reference"]: e for e in closed["exposures"]}
    assert by_order["ORD-1"]["written_off_units"] == 18  # 30 - 12 returned
    assert by_order["ORD-2"]["written_off_units"] == 10
    rows = warehouse.execute("SELECT kind, qty_units FROM recall_recoveries ORDER BY id").fetchall()
    assert [(row["kind"], row["qty_units"]) for row in rows] == [
        ("returned", 12),
        ("written_off", 18),
        ("written_off", 10),
    ]
    summary = recall_reports.recall_summary(warehouse, number)
    assert summary["accounted_units"] == 40
    assert summary["recovery_rate_bp"] == 10_000
    # A closed recall takes no further recoveries.
    with pytest.raises(StateError):
        recover(warehouse, number, qty=1)


def test_close_requires_containment_even_with_nothing_shipped(
    warehouse: sqlite3.Connection,
) -> None:
    opened = open_scope(warehouse, lot_codes=["LOT-B"])  # on hand only
    assert opened["shipped_units"] == 0
    assert opened["outstanding_units"] == 0
    summary = recall_reports.recall_summary(warehouse, opened["number"])
    assert summary["recovery_rate_bp"] is None  # undefined, not perfect
    with pytest.raises(StateError):
        recall_recovery.close_recall(warehouse, opened["number"])
    recall.contain_recall(warehouse, opened["number"])
    closed = recall_recovery.close_recall(warehouse, opened["number"])
    assert closed["status"] == "closed"


@pytest.mark.parametrize(
    ("shipped", "accounted", "expected_bp"),
    [
        (3, 1, 3333),
        (3, 2, 6667),  # half-up, unlike the claims floor
        (6, 1, 1667),
        (32, 1, 313),  # exactly 312.5 bp rounds up
        (32, 31, 9688),  # 9687.5 rounds up
        (40, 40, 10_000),
        (40, 0, 0),
    ],
)
def test_recovery_rate_bp_half_up(
    warehouse: sqlite3.Connection, shipped: int, accounted: int, expected_bp: int
) -> None:
    # A dedicated lot shipped in exactly ``shipped`` units.
    customer = int(warehouse.execute("SELECT id FROM customers WHERE code='ACME'").fetchone()[0])
    product = int(warehouse.execute("SELECT id FROM products WHERE sku='SKU-1'").fetchone()[0])
    location = int(warehouse.execute("SELECT id FROM locations").fetchone()[0])
    lot = seed_lot(warehouse, product, "LOT-RATE", expiry_date="2027-02-01")
    ship(
        warehouse,
        customer_id=customer,
        product_id=product,
        lot_id=lot,
        location_id=location,
        reference="ORD-RATE",
        qty=shipped,
    )
    number = open_scope(warehouse, lot_codes=["LOT-RATE"])["number"]
    if accounted:
        recover(warehouse, number, order="ORD-RATE", lot="LOT-RATE", qty=accounted)
    summary = recall_reports.recall_summary(warehouse, number)
    assert summary["recovery_rate_bp"] == expected_bp


def test_seeded_recovery_matches_independent_model(warehouse: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    number = open_scope(warehouse, lot_codes=["LOT-A"])["number"]
    seed_rma(warehouse)
    outstanding = {"ORD-1": 30, "ORD-2": 10}
    accounted = 0
    kinds = ["returned", "destroyed", "written_off"]
    while sum(outstanding.values()) > 0:
        order = rng.choice([ref for ref, left in outstanding.items() if left > 0])
        qty = rng.randrange(1, outstanding[order] + 1)
        kind = rng.choice(kinds)
        result = recover(
            warehouse,
            number,
            order=order,
            kind=kind,
            qty=qty,
            reference="RMA-2026-0003" if kind == "returned" else "",
            reason="" if kind == "returned" else "seeded accounting",
        )
        outstanding[order] -= qty
        accounted += qty
        assert result["outstanding_units"] == sum(outstanding.values())
        for exposure in result["exposures"]:
            assert exposure["outstanding_units"] == outstanding[exposure["order_reference"]]
            assert exposure["outstanding_units"] >= 0
    summary = recall_reports.recall_summary(warehouse, number)
    assert summary["accounted_units"] == accounted == 40
    ledger_total = warehouse.execute(
        "SELECT COALESCE(SUM(qty_units), 0) AS n FROM recall_recoveries"
    ).fetchone()
    assert int(ledger_total["n"]) == 40


# ---------------------------------------------------------------- reports


def test_notification_list_aggregates_and_marks_per_customer(
    warehouse: sqlite3.Connection,
) -> None:
    # BETA also received LOT-A units (order customer differs from the
    # product owner in the seeded data, as with a transferred order).
    beta = seed_customer(warehouse, "BETA")
    warehouse.execute("UPDATE customers SET email = 'qa@beta.example' WHERE id = ?", (beta,))
    product = int(warehouse.execute("SELECT id FROM products WHERE sku='SKU-1'").fetchone()[0])
    lot = int(warehouse.execute("SELECT id FROM lots WHERE lot_code='LOT-A'").fetchone()[0])
    location = int(warehouse.execute("SELECT id FROM locations").fetchone()[0])
    ship(
        warehouse,
        customer_id=beta,
        product_id=product,
        lot_id=lot,
        location_id=location,
        reference="ORD-9",
        qty=7,
    )
    warehouse.commit()

    number = open_scope(warehouse, lot_codes=["LOT-A"])["number"]
    listing = recall_reports.notification_list(warehouse, number)
    assert listing["customer_count"] == 2
    assert listing["shipped_units"] == 47
    by_code = {c["customer_code"]: c for c in listing["customers"]}
    assert by_code["ACME"]["shipped_units"] == 40
    assert len(by_code["ACME"]["orders"]) == 2
    assert by_code["BETA"]["shipped_units"] == 7
    assert by_code["BETA"]["customer_email"] == "qa@beta.example"

    recall.mark_notified(warehouse, number, customer_code="ACME")
    remaining = recall_reports.notification_list(warehouse, number, only_unnotified=True)
    assert [c["customer_code"] for c in remaining["customers"]] == ["BETA"]
    assert remaining["shipped_units"] == 7
    # Re-marking keeps the first stamp and does not error.
    recall.mark_notified(warehouse, number, customer_code="ACME")
    summary = recall_reports.recall_summary(warehouse, number)
    assert summary["exposures_notified"] == 2
    assert summary["customers_exposed"] == 2


def test_open_recall_aging_boundaries(warehouse: sqlite3.Connection) -> None:
    first = open_scope(warehouse, lot_codes=["LOT-A"])["number"]
    second = open_scope(warehouse, lot_codes=["LOT-B"])["number"]
    warehouse.execute(
        "UPDATE recalls SET opened_at = '2026-12-20T23:59:59Z' WHERE number = ?", (first,)
    )
    warehouse.execute(
        "UPDATE recalls SET opened_at = '2026-12-26T00:00:00Z' WHERE number = ?", (second,)
    )
    warehouse.commit()
    aging = recall_reports.open_recall_aging(warehouse, as_of="2026-12-26")
    assert aging["open_count"] == 2
    ages = {row["number"]: row["age_days"] for row in aging["recalls"]}
    assert ages == {first: 6, second: 0}  # whole calendar days
    assert aging["recalls"][0]["number"] == first  # oldest first
    assert aging["outstanding_units"] == 40
    with pytest.raises(ValidationError, match="before recall"):
        recall_reports.open_recall_aging(warehouse, as_of="2026-12-19")
    # Closed recalls leave the aging report.
    recall.contain_recall(warehouse, second)
    recall_recovery.close_recall(warehouse, second)
    aging = recall_reports.open_recall_aging(warehouse, as_of="2026-12-26")
    assert [row["number"] for row in aging["recalls"]] == [first]


def test_customer_exposure_filters_reconcile(warehouse: sqlite3.Connection) -> None:
    first = open_scope(warehouse, lot_codes=["LOT-A"])["number"]
    recover(warehouse, first, qty=10)
    second = open_scope(warehouse, lot_codes=["LOT-A"])["number"]
    recall.contain_recall(warehouse, second)

    everything = recall_reports.customer_exposure(warehouse, customer_code="ACME")
    assert everything["shipped_units"] == 80  # both recalls snapshot 40
    assert everything["outstanding_units"] == 70
    customer = everything["customers"][0]
    assert customer["recall_count"] == 2
    assert customer["exposure_count"] == 4
    assert customer["recovery_rate_bp"] == 1250  # 10 of 80

    contained = recall_reports.customer_exposure(warehouse, status="contained")
    assert contained["shipped_units"] == 40
    assert contained["outstanding_units"] == 40
    by_number = recall_reports.customer_exposure(warehouse, number=first)
    assert by_number["outstanding_units"] == 30
