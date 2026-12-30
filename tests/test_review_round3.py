"""Round-3 adversarial review: concurrency, clock skew, ship accrual.

Each test was written against a suspected defect first. Concurrency
tests use two real connections to one file database racing on a
barrier: exactly one writer may win, the loser must get a typed
Frostline error (never a leaked ``sqlite3.IntegrityError``), and the
stored state must satisfy the invariant both writers checked.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from frostline import (
    billing,
    billing_extras_apply,
    billing_extras_runs,
    chambers_monitoring,
    counts,
    interchange,
    inventory,
    monitoring_alerts,
    observability,
    planning,
    planning_schedule,
)
from frostline import db as db_module
from frostline.errors import (
    CapacityError,
    FrostlineError,
    InsufficientStockError,
    StateError,
    ValidationError,
)
from frostline.timeutil import format_ts, utcnow
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)

NOW = "2026-12-26T00:00:00Z"


def race(db_path: Path, actions: list[Callable[[sqlite3.Connection], Any]]) -> list[Any]:
    """Run actions concurrently, one connection each; collect outcomes."""
    barrier = threading.Barrier(len(actions))
    outcomes: list[Any] = [None] * len(actions)

    def run(index: int, action: Callable[[sqlite3.Connection], Any]) -> None:
        conn = db_module.connect(db_path)
        try:
            barrier.wait(timeout=10)
            outcomes[index] = action(conn)
        except BaseException as exc:  # outcomes are asserted by the caller
            outcomes[index] = exc
        finally:
            conn.close()

    threads = [
        threading.Thread(target=run, args=(index, action)) for index, action in enumerate(actions)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert all(not thread.is_alive() for thread in threads)
    return outcomes


def seeded_file_db(tmp_path: Path, *, capacity: int = 0, qty: int = 10, reserved: int = 0) -> Path:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    chamber = seed_chamber(conn)
    location = seed_location(conn, chamber, capacity_units=capacity)
    customer = seed_customer(conn)
    product = seed_product(conn, customer)
    lot = seed_lot(conn, product)
    seed_stock_row(conn, lot_id=lot, location_id=location, qty=qty, reserved=reserved)
    conn.close()
    return path


def stock_state(path: Path) -> tuple[int, int]:
    conn = db_module.connect(path)
    try:
        row = conn.execute("SELECT qty_units, reserved_units FROM stock").fetchone()
        return int(row[0]), int(row[1])
    finally:
        conn.close()


def assert_one_winner(outcomes: list[Any], error_type: type[Exception]) -> None:
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], error_type), outcomes
    assert not isinstance(errors[0], sqlite3.Error), outcomes


# -- concurrency -------------------------------------------------------------


def test_concurrent_reserves_never_over_reserve(tmp_path: Path) -> None:
    path = seeded_file_db(tmp_path, qty=10)
    outcomes = race(
        path,
        [
            lambda conn: inventory.reserve_units(conn, lot_id=1, location_code="A-01-1", qty=10),
            lambda conn: inventory.reserve_units(conn, lot_id=1, location_code="A-01-1", qty=10),
        ],
    )
    assert_one_winner(outcomes, InsufficientStockError)
    assert stock_state(path) == (10, 10)


def test_concurrent_releases_never_go_negative(tmp_path: Path) -> None:
    path = seeded_file_db(tmp_path, qty=10, reserved=10)
    outcomes = race(
        path,
        [
            lambda conn: inventory.release_units(conn, lot_id=1, location_code="A-01-1", qty=10),
            lambda conn: inventory.release_units(conn, lot_id=1, location_code="A-01-1", qty=10),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert stock_state(path) == (10, 0)


def test_concurrent_removes_never_go_negative(tmp_path: Path) -> None:
    path = seeded_file_db(tmp_path, qty=10)
    outcomes = race(
        path,
        [
            lambda conn: inventory.remove_stock(
                conn, lot_id=1, location_code="A-01-1", qty=10, kind="dispose"
            ),
            lambda conn: inventory.remove_stock(
                conn, lot_id=1, location_code="A-01-1", qty=10, kind="dispose"
            ),
        ],
    )
    assert_one_winner(outcomes, InsufficientStockError)
    assert stock_state(path) == (0, 0)


def test_concurrent_adds_respect_capacity(tmp_path: Path) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    chamber = seed_chamber(conn)
    seed_location(conn, chamber, capacity_units=10)
    customer = seed_customer(conn)
    product = seed_product(conn, customer)
    seed_lot(conn, product, "LOT-1")
    seed_lot(conn, product, "LOT-2")
    conn.close()
    outcomes = race(
        path,
        [
            lambda conn: inventory.add_stock(conn, lot_id=1, location_code="A-01-1", qty=10),
            lambda conn: inventory.add_stock(conn, lot_id=2, location_code="A-01-1", qty=10),
        ],
    )
    assert_one_winner(outcomes, CapacityError)
    conn = db_module.connect(path)
    try:
        total = conn.execute("SELECT COALESCE(SUM(qty_units), 0) FROM stock").fetchone()[0]
        assert int(total) == 10
    finally:
        conn.close()


def test_concurrent_count_completion_applies_variance_once(tmp_path: Path) -> None:
    path = seeded_file_db(tmp_path, qty=10)
    conn = db_module.connect(path)
    count = counts.start_count(conn, location_code="A-01-1")
    counts.record_count_line(conn, int(count["id"]), lot_reference=1, counted_qty=15)
    conn.close()
    outcomes = race(
        path,
        [
            lambda conn: counts.complete_count(conn, int(count["id"])),
            lambda conn: counts.complete_count(conn, int(count["id"])),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert stock_state(path) == (15, 0)


def test_concurrent_credit_applications_spend_note_once(tmp_path: Path) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    customer = seed_customer(conn)
    for number in ("INV-1", "INV-2"):
        conn.execute(
            "INSERT INTO invoices (customer_id, number, status, total_cents, created_at) "
            "VALUES (?, ?, 'issued', 10000, ?)",
            (customer, number, NOW),
        )
    conn.execute(
        "INSERT INTO credit_notes (customer_id, invoice_id, number, amount_cents, "
        "reason, issued_at, created_at) VALUES (?, 1, 'CN-1', 10000, 'goodwill', ?, ?)",
        (customer, NOW, NOW),
    )
    conn.commit()
    conn.close()
    outcomes = race(
        path,
        [
            lambda conn: billing_extras_apply.apply_credit(conn, "CN-1", "INV-1"),
            lambda conn: billing_extras_apply.apply_credit(conn, "CN-1", "INV-2"),
        ],
    )
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], FrostlineError), outcomes
    conn = db_module.connect(path)
    try:
        paid = conn.execute("SELECT COALESCE(SUM(paid_cents), 0) FROM invoices").fetchone()[0]
        applied = conn.execute("SELECT applied_cents FROM credit_notes").fetchone()[0]
        payments = conn.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM payments").fetchone()[0]
        assert (int(paid), int(applied), int(payments)) == (10000, 10000, 10000)
    finally:
        conn.close()


def test_transaction_rolls_back_and_nests_safely(conn: sqlite3.Connection) -> None:
    with db_module.transaction(conn):
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('outer', '1') "
            "ON CONFLICT(key) DO UPDATE SET value = '1'"
        )
        with db_module.transaction(conn):
            conn.execute(
                "INSERT INTO settings (key, value) VALUES ('inner', '1') "
                "ON CONFLICT(key) DO UPDATE SET value = '1'"
            )
    assert db_module.get_setting(conn, "outer") == "1"
    assert db_module.get_setting(conn, "inner") == "1"
    with pytest.raises(RuntimeError), db_module.transaction(conn):
        conn.execute("UPDATE settings SET value = '2' WHERE key = 'outer'")
        raise RuntimeError("boom")
    assert db_module.get_setting(conn, "outer") == "1"


# -- future-dated readings ---------------------------------------------------


def seed_sensor(conn: sqlite3.Connection, chamber_id: int, status: str = "active") -> int:
    cursor = conn.execute(
        "INSERT INTO sensors (chamber_id, code, status, created_at) VALUES (?, 'S1', ?, ?)",
        (chamber_id, status, NOW),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def test_future_reading_beyond_clock_skew_is_rejected(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    seed_sensor(conn, chamber)
    far_future = format_ts(utcnow() + timedelta(days=30))
    with pytest.raises(ValidationError, match="future"):
        chambers_monitoring.record_reading(
            conn, sensor_code="S1", temp_milli=-5_000, recorded_at=far_future
        )
    # Nothing stored, no excursion poisoned open.
    assert conn.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM excursions").fetchone()[0] == 0


def test_reading_within_clock_skew_is_accepted(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    seed_sensor(conn, chamber)
    soon = format_ts(utcnow() + timedelta(minutes=10))
    result = chambers_monitoring.record_reading(
        conn, sensor_code="S1", temp_milli=-21_000, recorded_at=soon
    )
    assert result["excursion_action"] == "none"


# -- manual ship accrual -----------------------------------------------------


def accrual_fixture(conn: sqlite3.Connection) -> tuple[int, str, str]:
    chamber = seed_chamber(conn)
    seed_location(conn, chamber)
    customer = seed_customer(conn)
    product = seed_product(conn, customer)
    lot = seed_lot(conn, product)
    today = utcnow().date()
    return lot, today.isoformat(), (today + timedelta(days=9)).isoformat()


def test_manual_ship_stops_storage_accrual(conn: sqlite3.Connection) -> None:
    lot, start, end = accrual_fixture(conn)
    inventory.add_stock(conn, lot_id=lot, location_code="A-01-1", qty=100)
    inventory.remove_stock(conn, lot_id=lot, location_code="A-01-1", qty=40, kind="ship")
    accrual = billing.storage_accrual(
        conn, customer_code="ACME", period_start=start, period_end=end
    )
    # 60 units remain stored for all 10 days; shipped units left storage.
    assert accrual["unit_days"] == 600
    assert accrual["lots"][0]["closing_units"] == 60


def test_order_ship_leg_does_not_double_count_pick(conn: sqlite3.Connection) -> None:
    lot, start, end = accrual_fixture(conn)
    inventory.add_stock(conn, lot_id=lot, location_code="A-01-1", qty=100)
    inventory.remove_stock(conn, lot_id=lot, location_code="A-01-1", qty=100, kind="pick")
    conn.execute(
        "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
        "qty_units, reference, actor, note, created_at) "
        "VALUES ('ship', ?, NULL, NULL, -100, 'ORD-1', 'sam', 'staging to carrier', ?)",
        (lot, format_ts(utcnow())),
    )
    conn.commit()
    accrual = billing.storage_accrual(
        conn, customer_code="ACME", period_start=start, period_end=end
    )
    assert accrual["unit_days"] == 0


# -- snapshot import guards --------------------------------------------------


def snapshot(**entities: list[dict[str, Any]]) -> dict[str, Any]:
    document: dict[str, Any] = {"format": "frostline-snapshot", "schema_version": 1}
    document.update(entities)
    return document


def test_snapshot_update_cannot_resurrect_closed_customer(conn: sqlite3.Connection) -> None:
    seed_customer(conn, status="closed")
    summary = interchange.import_snapshot(
        conn,
        snapshot(customers=[{"code": "ACME", "name": "Acme Foods", "status": "active"}]),
        on_conflict="update",
    )
    assert summary["applied"] is False
    assert summary["errors"]
    row = conn.execute("SELECT status FROM customers WHERE code = 'ACME'").fetchone()
    assert row[0] == "closed"


def test_snapshot_update_cannot_launder_damaged_lot(conn: sqlite3.Connection) -> None:
    customer = seed_customer(conn)
    product = seed_product(conn, customer)
    seed_lot(conn, product, status="damaged")
    summary = interchange.import_snapshot(
        conn,
        snapshot(
            lots=[
                {
                    "customer_code": "ACME",
                    "sku": "SKU-1",
                    "lot_code": "LOT-1",
                    "status": "available",
                }
            ]
        ),
        on_conflict="update",
    )
    assert summary["applied"] is False
    assert conn.execute("SELECT status FROM lots").fetchone()[0] == "damaged"


def test_snapshot_stock_respects_capacity_and_temperature(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    seed_location(conn, chamber, capacity_units=10)
    ambient = seed_chamber(
        conn,
        "AM-01",
        kind="ambient",
        temp_min_milli=10_000,
        temp_max_milli=30_000,
        target_milli=20_000,
    )
    seed_location(conn, ambient, "AM-01-1")
    customer = seed_customer(conn)
    product = seed_product(conn, customer)
    seed_lot(conn, product)
    over_capacity = interchange.import_snapshot(
        conn,
        snapshot(
            stock=[
                {
                    "customer_code": "ACME",
                    "sku": "SKU-1",
                    "lot_code": "LOT-1",
                    "location_code": "A-01-1",
                    "qty_units": 11,
                }
            ]
        ),
    )
    assert over_capacity["applied"] is False
    wrong_temperature = interchange.import_snapshot(
        conn,
        snapshot(
            stock=[
                {
                    "customer_code": "ACME",
                    "sku": "SKU-1",
                    "lot_code": "LOT-1",
                    "location_code": "AM-01-1",
                    "qty_units": 5,
                }
            ]
        ),
    )
    assert wrong_temperature["applied"] is False
    assert conn.execute("SELECT COUNT(*) FROM stock").fetchone()[0] == 0


def test_snapshot_location_shrink_below_stored_is_rejected(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    location = seed_location(conn, chamber, capacity_units=100)
    customer = seed_customer(conn)
    product = seed_product(conn, customer)
    lot = seed_lot(conn, product)
    seed_stock_row(conn, lot_id=lot, location_id=location, qty=40)
    summary = interchange.import_snapshot(
        conn,
        snapshot(
            locations=[
                {
                    "code": "A-01-1",
                    "chamber_code": "FZ-01",
                    "capacity_units": 10,
                    "status": "active",
                }
            ]
        ),
        on_conflict="update",
    )
    assert summary["applied"] is False
    assert conn.execute("SELECT capacity_units FROM locations").fetchone()[0] == 100


def test_snapshot_hostile_numbers_are_row_errors_not_crashes(conn: sqlite3.Connection) -> None:
    summary = interchange.import_snapshot(
        conn,
        snapshot(
            customers=[
                {"code": "ACME", "name": "Acme", "credit_limit_cents": 10**40},
                {"code": "BETA", "name": "Beta", "billing_terms_days": -1},
            ]
        ),
    )
    assert summary["applied"] is False
    assert len(summary["errors"]) == 2
    assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0


# -- alert rules -------------------------------------------------------------


def warm_readings(conn: sqlite3.Connection, sensor_id: int) -> None:
    for index in range(4):
        conn.execute(
            "INSERT INTO readings (sensor_id, recorded_at, temp_milli, source) "
            "VALUES (?, ?, -16000, 'manual')",
            (sensor_id, f"2026-12-26T00:{index * 15:02d}:00Z"),
        )
    conn.commit()


WARM_RULE = [{"name": "warm", "deviation_milli": 1000, "sustained_minutes": 30}]


def test_alert_ignores_faulty_sensor(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    sensor = seed_sensor(conn, chamber, status="faulty")
    warm_readings(conn, sensor)
    report = monitoring_alerts.evaluate_alerts(conn, WARM_RULE, at="2026-12-26T01:00:00Z")
    assert report["alerts_fired"] == 0


def test_alert_ignores_decommissioned_chamber(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn, status="decommissioned")
    sensor = seed_sensor(conn, chamber)
    warm_readings(conn, sensor)
    report = monitoring_alerts.evaluate_alerts(conn, WARM_RULE, at="2026-12-26T01:00:00Z")
    assert report["alerts_fired"] == 0


def test_alert_does_not_fire_on_stale_evidence(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    sensor = seed_sensor(conn, chamber)
    warm_readings(conn, sensor)
    fresh = monitoring_alerts.evaluate_alerts(conn, WARM_RULE, at="2026-12-26T01:00:00Z")
    assert fresh["alerts_fired"] == 1
    stale = monitoring_alerts.evaluate_alerts(conn, WARM_RULE, at="2027-01-05T01:00:00Z")
    assert stale["alerts_fired"] == 0


# -- planning read-only + observability redaction ----------------------------


def test_planning_never_writes(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    location = seed_location(conn, chamber, capacity_units=100)
    customer = seed_customer(conn)
    product = seed_product(conn, customer)
    lot = seed_lot(conn, product)
    seed_stock_row(conn, lot_id=lot, location_id=location, qty=10)
    before = conn.total_changes
    planning.replenishment_plan(conn, threshold_percent=25, window_days=28)
    planning.slotting_analysis(conn, window_days=90, prime_aisles=2)
    planning_schedule.dock_schedule(
        conn,
        doors=2,
        inbound_minutes=60,
        outbound_minutes=45,
        day_start="06:00",
        day_end="18:00",
    )
    planning_schedule.task_queue(
        conn,
        count_due_days=30,
        expiry_within_days=14,
        minutes={
            "excursion": 11,
            "receipt": 22,
            "order_pick": 33,
            "order_ship": 44,
            "count": 55,
            "expiry_sweep": 66,
            "near_expiry": 77,
            "invoice_overdue": 88,
        },
    )
    planning_schedule.capacity_forecast(conn, days=14)
    assert conn.total_changes == before
    assert not conn.in_transaction


def test_redaction_covers_nested_lists_and_auth_keys() -> None:
    with observability.bind_context(
        authorization="Bearer abc",
        items=[{"password": "hunter2"}, {"nested": [{"api_token": "xyz"}]}],
        actor="sam",
    ):
        context = observability.current_context()
    assert context["authorization"] == "***"
    assert context["items"][0]["password"] == "***"
    assert context["items"][1]["nested"][0]["api_token"] == "***"
    assert context["actor"] == "sam"


# -- proration boundaries (probed clean, pinned) -----------------------------


def test_proration_card_change_on_period_end_and_before_start(
    conn: sqlite3.Connection,
) -> None:
    customer = seed_customer(conn)
    product = seed_product(conn, customer)
    lot = seed_lot(conn, product)
    conn.execute(
        "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
        "qty_units, reference, actor, note, created_at) "
        "VALUES ('receive', ?, NULL, NULL, 100, '', 'sam', '', '2026-01-01T08:00:00Z')",
        (lot,),
    )
    conn.commit()
    billing.create_rate_card(
        conn,
        name="Expired rates",
        customer_code="ACME",
        effective_from="2025-01-01",
        effective_to="2025-12-31",
        storage_cents_per_unit_day=1,
    )
    billing.create_rate_card(
        conn,
        name="Old rates",
        customer_code="ACME",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
    )
    billing.create_rate_card(
        conn,
        name="New rates",
        customer_code="ACME",
        effective_from="2026-01-31",
        storage_cents_per_unit_day=20,
    )
    preview = billing_extras_runs.preview_charges_prorated(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    # The card ending the day before the period never prices a day;
    # the card starting on the last day prices exactly that day:
    # 30 days x 100 units x 10c + 1 day x 100 units x 20c.
    assert [
        (s["period_start"], s["period_end"], s["rate_card_name"]) for s in preview["segments"]
    ] == [
        ("2026-01-01", "2026-01-30", "Old rates"),
        ("2026-01-31", "2026-01-31", "New rates"),
    ]
    assert preview["unit_days"] == 3100
    assert preview["subtotal_cents"] == 30 * 100 * 10 + 100 * 20
