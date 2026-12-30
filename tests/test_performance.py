"""Performance probes on a bounded large dataset.

Seeds 10 chambers, 200 locations, 20 customers, 200 products, 2,000
lots with stock, 20,000 movements, and 2,000 orders/invoices/receipts
by direct SQL (test data, not product code), then checks that the hot
read paths — dashboard, occupancy, FEFO planning, storage accrual —
stay fast and use indexes instead of full table scans.

The index assertions are the real gate: timings on shared CI hardware
vary, but a plan that regresses from SEARCH to SCAN on movements,
lots, invoices, or receipts is a defect regardless of wall clock.
Bounds are deliberately generous (an order of magnitude above local
measurements) so the suite stays green under load while still
catching accidental quadratic behaviour.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator

import pytest

from frostline import billing, reports
from frostline import db as db_module
from frostline.indexes_schema import apply_indexes, indexes_present
from frostline.inventory_queries import plan_fefo, verify_inventory

CHAMBERS = 10
LOCATIONS = 200
CUSTOMERS = 20
PRODUCTS = 200
LOTS = 2000
MOVEMENTS_PER_LOT = 10


def seed_large(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    for c in range(CHAMBERS):
        cur.execute(
            "INSERT INTO chambers (id, code, name, kind, temp_min_milli, "
            "temp_max_milli, target_milli, status, created_at) "
            "VALUES (?, ?, ?, 'freezer', -25000, -18000, -21000, 'active', "
            "'2026-01-01T00:00:00Z')",
            (c + 1, f"FZ-{c:02d}", f"Freezer {c}"),
        )
    for i in range(LOCATIONS):
        cur.execute(
            "INSERT INTO locations (id, chamber_id, code, kind, capacity_units, "
            "status, created_at) VALUES (?, ?, ?, 'pallet', 1000, 'active', "
            "'2026-01-01T00:00:00Z')",
            (i + 1, i % CHAMBERS + 1, f"L-{i:03d}"),
        )
    for cu in range(CUSTOMERS):
        cur.execute(
            "INSERT INTO customers (id, code, name, status, created_at) "
            "VALUES (?, ?, ?, 'active', '2026-01-01T00:00:00Z')",
            (cu + 1, f"CUST-{cu:02d}", f"Customer {cu}"),
        )
    for p in range(PRODUCTS):
        cur.execute(
            "INSERT INTO products (id, customer_id, sku, name, temp_class, status, "
            "created_at) VALUES (?, ?, ?, ?, 'frozen', 'active', '2026-01-01T00:00:00Z')",
            (p + 1, p % CUSTOMERS + 1, f"SKU-{p:03d}", f"Product {p}"),
        )
    movements: list[tuple[object, ...]] = []
    for lot in range(LOTS):
        location_id = lot % LOCATIONS + 1
        cur.execute(
            "INSERT INTO lots (id, product_id, lot_code, expiry_date, received_at, "
            "status, created_at) VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z', "
            "'available', '2026-01-01T00:00:00Z')",
            (lot + 1, lot % PRODUCTS + 1, f"LOT-{lot:04d}", f"2027-{(lot % 12) + 1:02d}-15"),
        )
        # Ledger: receive 60, then nine adjusts netting -6, leaving 54.
        cur.execute(
            "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, "
            "updated_at) VALUES (?, ?, 54, 0, '2026-01-01T00:00:00Z')",
            (lot + 1, location_id),
        )
        movements.append(("receive", lot + 1, None, location_id, 60, "2026-01-02T00:00:00Z"))
        movements.extend(
            (
                "adjust",
                lot + 1,
                location_id if k % 2 == 0 else None,
                None if k % 2 == 0 else location_id,
                -2 if k % 2 == 0 else 1,
                f"2026-{2 + k:02d}-15T00:00:00Z",
            )
            for k in range(MOVEMENTS_PER_LOT - 1)
        )
    cur.executemany(
        "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
        "qty_units, reference, actor, note, created_at) "
        "VALUES (?, ?, ?, ?, ?, 'SEED', 'operator', '', ?)",
        movements,
    )
    order_statuses = ("draft", "confirmed", "picking", "packed", "shipped")
    invoice_statuses = ("draft", "issued", "overdue", "paid")
    receipt_statuses = ("expected", "arrived", "completed")
    for i in range(2000):
        cur.execute(
            "INSERT INTO orders (customer_id, reference, status, requested_ship_at, "
            "created_at) VALUES (?, ?, ?, '2026-12-26T09:00:00Z', '2026-12-01T00:00:00Z')",
            (i % CUSTOMERS + 1, f"ORD-{i}", order_statuses[i % len(order_statuses)]),
        )
        cur.execute(
            "INSERT INTO invoices (customer_id, number, status, period_start, "
            "period_end, total_cents, paid_cents, created_at) "
            "VALUES (?, ?, ?, '2026-11-01', '2026-11-30', 10000, 0, "
            "'2026-12-01T00:00:00Z')",
            (i % CUSTOMERS + 1, f"INV-{i}", invoice_statuses[i % len(invoice_statuses)]),
        )
        cur.execute(
            "INSERT INTO receipts (customer_id, reference, status, expected_at, "
            "created_at) VALUES (?, ?, ?, ?, '2026-12-01T00:00:00Z')",
            (
                i % CUSTOMERS + 1,
                f"RCV-{i}",
                receipt_statuses[i % len(receipt_statuses)],
                f"2026-12-{(i % 28) + 1:02d}T08:00:00Z",
            ),
        )
    for i in range(500):
        cur.execute(
            "INSERT INTO sensors (id, chamber_id, code, status, created_at) "
            "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z')",
            (i + 1, i % CHAMBERS + 1, f"S-{i}", "faulty" if i % 10 == 0 else "active"),
        )
        cur.execute(
            "INSERT INTO excursions (chamber_id, sensor_id, started_at, peak_milli, "
            "direction, severity, status) VALUES (?, ?, '2026-12-20T00:00:00Z', "
            "-5000, 'above', ?, ?)",
            (
                i % CHAMBERS + 1,
                i + 1,
                "critical" if i % 3 == 0 else "major",
                ("open", "acknowledged", "resolved")[i % 3],
            ),
        )
    conn.commit()


@pytest.fixture(scope="module")
def large() -> Iterator[sqlite3.Connection]:
    conn = db_module.connect(":memory:")
    seed_large(conn)
    apply_indexes(conn)
    yield conn
    conn.close()


def plan_text(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> str:
    return "\n".join(str(row[3]) for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params))


def timed(fn: object) -> tuple[object, float]:
    start = time.perf_counter()
    result = fn()  # type: ignore[operator]
    return result, time.perf_counter() - start


def test_indexes_apply_idempotently(large: sqlite3.Connection) -> None:
    assert indexes_present(large)
    apply_indexes(large)  # second application is a no-op, not an error
    assert indexes_present(large)


def test_dashboard_fast_and_indexed(large: sqlite3.Connection) -> None:
    result, seconds = timed(lambda: reports.dashboard(large))
    assert result["units_on_hand"] == LOTS * 54  # type: ignore[index]
    assert seconds < 2.0, f"dashboard took {seconds:.2f}s"
    expiring = plan_text(
        large,
        "SELECT COUNT(DISTINCT lo.id), COALESCE(SUM(s.qty_units), 0) "
        "FROM lots lo JOIN stock s ON s.lot_id = lo.id AND s.qty_units > 0 "
        "WHERE lo.status = 'available' AND lo.expiry_date != '' "
        "AND lo.expiry_date >= ? AND lo.expiry_date <= ?",
        ("2026-12-26", "2027-01-25"),
    )
    assert "SCAN lo" not in expiring, expiring
    receipts = plan_text(
        large,
        "SELECT r.reference FROM receipts r JOIN customers c ON c.id = r.customer_id "
        "WHERE substr(r.expected_at, 1, 10) = ? "
        "AND r.status IN ('expected', 'arrived', 'receiving') "
        "ORDER BY r.expected_at, r.reference",
        ("2026-12-26",),
    )
    assert "SCAN r" not in receipts, receipts
    unpaid = plan_text(
        large,
        "SELECT COUNT(*), COALESCE(SUM(total_cents - paid_cents), 0) "
        "FROM invoices WHERE status IN ('issued', 'overdue')",
    )
    assert "SCAN invoices" not in unpaid, unpaid
    excursions = plan_text(
        large,
        "SELECT COUNT(*) FROM excursions WHERE severity = 'critical' "
        "AND status IN ('open', 'acknowledged')",
    )
    assert "SCAN excursions" not in excursions, excursions


def test_occupancy_fast(large: sqlite3.Connection) -> None:
    rows, seconds = timed(lambda: reports.occupancy_by_chamber(large))
    assert len(rows) == CHAMBERS  # type: ignore[arg-type]
    total = sum(
        int(row["used_capacity_units"]) + int(row["used_uncapacitated_units"])
        for row in rows  # type: ignore[union-attr]
    )
    assert total == LOTS * 54
    assert seconds < 2.0, f"occupancy took {seconds:.2f}s"


def test_fefo_plan_fast_and_indexed(large: sqlite3.Connection) -> None:
    plan, seconds = timed(lambda: plan_fefo(large, customer_code="CUST-00", sku="SKU-000", qty=100))
    assert sum(int(line["qty_units"]) for line in plan["lines"]) == 100  # type: ignore[index]
    assert seconds < 1.0, f"plan_fefo took {seconds:.2f}s"
    candidates = plan_text(
        large,
        "SELECT s.id FROM stock s JOIN lots l ON l.id = s.lot_id "
        "JOIN locations loc ON loc.id = s.location_id "
        "JOIN chambers ch ON ch.id = loc.chamber_id "
        "WHERE l.product_id = ? AND l.status = 'available'",
        (1,),
    )
    assert "SCAN" not in candidates, candidates


def test_storage_accrual_fast_and_indexed(large: sqlite3.Connection) -> None:
    accrual, seconds = timed(
        lambda: billing.storage_accrual(
            large, customer_code="CUST-00", period_start="2026-01-01", period_end="2026-01-31"
        )
    )
    # CUST-00 owns 10 products x 10 lots; each lot ends January at 54
    # units, so unit-days are bounded by 100 lots x 60 x 31 days.
    assert 0 < accrual["unit_days"] <= 100 * 60 * 31  # type: ignore[index]
    assert seconds < 2.0, f"storage_accrual took {seconds:.2f}s"
    movements = plan_text(
        large,
        "SELECT movements.kind, movements.qty_units FROM movements "
        "JOIN lots ON lots.id = movements.lot_id "
        "JOIN products ON products.id = lots.product_id "
        "WHERE products.customer_id = ? AND substr(movements.created_at, 1, 10) <= ?",
        (1, "2026-01-31"),
    )
    assert "SCAN movements" not in movements, movements
    by_date = plan_text(
        large,
        "SELECT substr(created_at, 1, 10) AS day, kind, SUM(ABS(qty_units)) "
        "FROM movements WHERE kind IN ('receive', 'pick', 'ship') "
        "AND substr(created_at, 1, 10) BETWEEN ? AND ? GROUP BY day, kind",
        ("2026-01-01", "2026-01-31"),
    )
    assert "SCAN movements" not in by_date, by_date


def test_verify_inventory_scales(large: sqlite3.Connection) -> None:
    result, seconds = timed(lambda: verify_inventory(large))
    assert result["ok"], result["drifted"][:3]  # type: ignore[index]
    assert result["lots_checked"] == LOTS  # type: ignore[index]
    # Per-lot reconciliation is O(lots) queries by design; the bound
    # only guards against accidental quadratic blow-ups.
    assert seconds < 10.0, f"verify_inventory took {seconds:.2f}s"


def test_supporting_indexes_used(large: sqlite3.Connection) -> None:
    payments = plan_text(
        large,
        "SELECT COALESCE(SUM(amount_cents), 0) FROM payments WHERE invoice_id = ?",
        (1,),
    )
    assert "SCAN payments" not in payments, payments
    damage = plan_text(
        large,
        "SELECT COUNT(*) FROM damage_events WHERE lot_id = ? AND status = 'open'",
        (1,),
    )
    assert "SCAN damage_events" not in damage, damage
    counts = plan_text(
        large,
        "SELECT id FROM counts WHERE location_id = ? AND status = 'open'",
        (1,),
    )
    assert "SCAN counts" not in counts, counts
    allocations = plan_text(
        large,
        "SELECT COALESCE(SUM(qty_units), 0) FROM allocations "
        "WHERE lot_id = ? AND status IN ('reserved', 'picked')",
        (1,),
    )
    assert "SCAN allocations" not in allocations, allocations
    orders = plan_text(
        large,
        "SELECT reference FROM orders WHERE status IN ('confirmed', 'picking', 'packed') "
        "ORDER BY requested_ship_at LIMIT 50",
    )
    assert "SCAN orders" not in orders, orders
