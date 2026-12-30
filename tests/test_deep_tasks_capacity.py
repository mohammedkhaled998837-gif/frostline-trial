"""Deep edge-case tests for the labour task queue and capacity forecast.

Round-4 test-density unit: scoring boundaries, caps, exclusions, and
projection clamps, each with exact expected numbers.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import planning_capacity, planning_schedule
from frostline.errors import ValidationError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_excursion,
    seed_location,
    seed_lot,
    seed_order,
    seed_product,
    seed_receipt,
    seed_sensor,
    seed_stock_row,
)

DAY = "2026-12-26"
NOW = "2026-12-26T12:00:00Z"

# This site's stated planning policy: task minutes and windows are
# operator choices with no built-in values, so tests state them.
TASK_MINUTES = {
    "excursion": 20,
    "receipt": 45,
    "order_pick": 30,
    "order_ship": 15,
    "count": 25,
    "expiry_sweep": 30,
    "near_expiry": 15,
    "invoice_overdue": 10,
}


def warehouse(conn: sqlite3.Connection) -> tuple[int, int, int]:
    """(chamber_id, customer_id, product_id) for a frozen product."""
    chamber_id = seed_chamber(conn)
    customer_id = seed_customer(conn)
    product_id = seed_product(conn, customer_id)
    return chamber_id, customer_id, product_id


def tasks_by_type(conn: sqlite3.Connection, **kwargs: object) -> dict[str, list[dict]]:
    policy: dict[str, object] = {
        "count_due_days": 30,
        "expiry_within_days": 14,
        "minutes": TASK_MINUTES,
    }
    policy.update(kwargs)
    result = planning_schedule.task_queue(conn, as_of=NOW, **policy)  # type: ignore[arg-type]
    grouped: dict[str, list[dict]] = {}
    for task in result["tasks"]:
        grouped.setdefault(task["type"], []).append(task)
    return grouped


def test_task_queue_empty_warehouse(conn: sqlite3.Connection) -> None:
    result = planning_schedule.task_queue(
        conn, as_of=NOW, count_due_days=30, expiry_within_days=14, minutes=TASK_MINUTES
    )
    assert result["tasks"] == []
    assert result["summary"] == {"tasks": 0, "estimated_minutes": 0, "by_type": {}}


def test_task_queue_excursion_score_age_bonus_is_capped(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    seed_excursion(conn, chamber_id, sensor_id, started_at="2026-12-20T12:00:00Z")
    task = tasks_by_type(conn)["excursion"][0]
    # 100 base + 30 critical + age bonus capped at 20, however old.
    assert task["priority_score"] == 150.0
    assert task["estimated_minutes"] == 20


def test_task_queue_acknowledged_excursion_is_not_queued(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    seed_excursion(conn, chamber_id, sensor_id, status="acknowledged")
    assert "excursion" not in tasks_by_type(conn)


def test_task_queue_expiry_today_is_near_yesterday_is_sweep(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    location_id = seed_location(conn, chamber_id, "P-01")
    for lot_code, expiry in (("TODAY", DAY), ("YESTERDAY", "2026-12-25")):
        lot_id = seed_lot(conn, product_id, lot_code, expiry_date=expiry)
        seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=10)
    grouped = tasks_by_type(conn)
    assert grouped["expiry_sweep"][0]["priority_score"] == 90.0
    assert "1 expired lots holding 10 units" in grouped["expiry_sweep"][0]["detail"]
    assert grouped["near_expiry"][0]["priority_score"] == 50.0


def test_task_queue_near_expiry_zero_window_only_today(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    location_id = seed_location(conn, chamber_id, "P-01")
    lot_id = seed_lot(conn, product_id, "TOMORROW", expiry_date="2026-12-27")
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=10)
    assert "near_expiry" not in tasks_by_type(conn, expiry_within_days=0)
    assert "near_expiry" in tasks_by_type(conn, expiry_within_days=1)


def test_task_queue_expected_receipt_timing(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_receipt(conn, customer_id, "RCV-FUTURE", expected_at="2026-12-27T08:00:00Z")
    seed_receipt(conn, customer_id, "RCV-TODAY", expected_at=f"{DAY}T20:00:00Z")
    seed_receipt(conn, customer_id, "RCV-ARRIVED", status="arrived", arrived_at=NOW)
    grouped = tasks_by_type(conn)["receipt"]
    by_ref = {task["reference"]: task for task in grouped}
    assert set(by_ref) == {"RCV-TODAY", "RCV-ARRIVED"}
    assert by_ref["RCV-TODAY"]["priority_score"] == 70.0
    assert by_ref["RCV-ARRIVED"]["priority_score"] == 80.0


def test_task_queue_packed_order_ship_task(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_order(conn, customer_id, "ORD-PACKED", status="packed")
    task = tasks_by_type(conn)["order_ship"][0]
    assert task["priority_score"] == 75.0
    assert task["estimated_minutes"] == 15


def test_task_queue_pick_priority_bonus_capped_and_overdue(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_order(conn, customer_id, "ORD-HOT", priority=50, ship_at="2026-12-26T08:00:00Z")
    task = tasks_by_type(conn)["order_pick"][0]
    # 60 base + priority bonus capped at 20 + 15 for the passed ship time.
    assert task["priority_score"] == 95.0
    assert "ship time passed" in task["detail"]


def seed_invoice_row(
    conn: sqlite3.Connection,
    customer_id: int,
    number: str,
    *,
    status: str = "issued",
    due_at: str = "2026-12-01",
    total_cents: int = 10000,
    paid_cents: int = 0,
) -> int:
    cursor = conn.execute(
        "INSERT INTO invoices (customer_id, number, status, issued_at, due_at, "
        "total_cents, paid_cents, created_at) VALUES (?, ?, ?, '2026-11-01T00:00:00Z', "
        "?, ?, ?, ?)",
        (customer_id, number, status, due_at, total_cents, paid_cents, NOW),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def test_task_queue_invoice_overdue_weeks_bonus_capped(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_invoice_row(conn, customer_id, "INV-OLD", due_at="2026-01-01")
    seed_invoice_row(conn, customer_id, "INV-TODAY", due_at=DAY)
    seed_invoice_row(conn, customer_id, "INV-PAID", status="paid", paid_cents=10000)
    tasks = tasks_by_type(conn)["invoice_overdue"]
    assert [task["reference"] for task in tasks] == ["INV-OLD"]
    assert tasks[0]["priority_score"] == 55.0  # 45 + weekly bonus capped at 10


def test_task_queue_count_due_exclusions(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    due_id = seed_location(conn, chamber_id, "P-DUE")
    open_id = seed_location(conn, chamber_id, "P-OPEN")
    empty_id = seed_location(conn, chamber_id, "P-EMPTY")
    lot_id = seed_lot(conn, product_id)
    seed_stock_row(conn, lot_id=lot_id, location_id=due_id, qty=5)
    seed_stock_row(conn, lot_id=lot_id, location_id=open_id, qty=5)
    conn.execute(
        "INSERT INTO counts (location_id, status, started_at) VALUES (?, 'open', ?)",
        (open_id, NOW),
    )
    conn.commit()
    assert empty_id  # seeded but holds nothing, so never count-due
    tasks = tasks_by_type(conn)["count"]
    assert [task["reference"] for task in tasks] == ["P-DUE"]
    # BUG (round 4, reported to builder): detail currently renders
    # "last counted None" because str(None)[:10] is truthy, so the
    # intended "never" fallback in _count_tasks never triggers.
    assert "last counted never" in tasks[0]["detail"]


def test_task_queue_minutes_override_and_limit(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_order(conn, customer_id, "ORD-1", status="packed")
    seed_order(conn, customer_id, "ORD-2", status="packed")
    result = planning_schedule.task_queue(
        conn,
        as_of=NOW,
        count_due_days=30,
        expiry_within_days=14,
        minutes={**TASK_MINUTES, "order_ship": 99},
        limit=1,
    )
    assert len(result["tasks"]) == 1
    assert result["tasks"][0]["estimated_minutes"] == 99
    assert result["summary"]["by_type"] == {"order_ship": {"tasks": 1, "estimated_minutes": 99}}


def test_task_queue_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="count due days"):
        planning_schedule.task_queue(
            conn, count_due_days=0, expiry_within_days=14, minutes=TASK_MINUTES
        )
    with pytest.raises(ValidationError, match="expiry within days"):
        planning_schedule.task_queue(
            conn, count_due_days=30, expiry_within_days=366, minutes=TASK_MINUTES
        )
    with pytest.raises(ValidationError, match="limit"):
        planning_schedule.task_queue(
            conn, count_due_days=30, expiry_within_days=14, minutes=TASK_MINUTES, limit=0
        )


# -- capacity forecast ------------------------------------------------------


def test_capacity_empty_and_chamber_filter(conn: sqlite3.Connection) -> None:
    result = planning_capacity.capacity_forecast(conn, days=14, as_of=DAY)
    assert result["chambers"] == []
    assert result["excluded_inbound"] == []
    assert result["summary"] == {"chambers": 0, "warnings": 0, "excluded_inbound_units": 0}
    seed_chamber(conn)
    assert (
        planning_capacity.capacity_forecast(conn, days=14, as_of=DAY, chamber_code="fz-01")[
            "summary"
        ]["chambers"]
        == 1
    )
    with pytest.raises(ValidationError, match="chamber not found"):
        planning_capacity.capacity_forecast(conn, days=14, as_of=DAY, chamber_code="NOPE")


def test_capacity_days_validation_and_horizon(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    assert (
        len(planning_capacity.capacity_forecast(conn, days=1, as_of=DAY)["chambers"][0]["daily"])
        == 1
    )
    assert (
        len(planning_capacity.capacity_forecast(conn, days=366, as_of=DAY)["chambers"][0]["daily"])
        == 366
    )
    with pytest.raises(ValidationError, match="days"):
        planning_capacity.capacity_forecast(conn, days=367, as_of=DAY)
    with pytest.raises(ValidationError, match="days"):
        planning_capacity.capacity_forecast(conn, days=0, as_of=DAY)


def test_capacity_decommissioned_excluded_maintenance_included(
    conn: sqlite3.Connection,
) -> None:
    seed_chamber(conn, "FZ-OLD", status="decommissioned")
    seed_chamber(conn, "FZ-MAINT", status="maintenance")
    result = planning_capacity.capacity_forecast(conn, days=14, as_of=DAY)
    assert [c["chamber_code"] for c in result["chambers"]] == ["FZ-MAINT"]


def _capacity_chamber(conn: sqlite3.Connection, *, capacity: int, qty: int) -> int:
    chamber_id, _customer, product_id = warehouse(conn)
    location_id = seed_location(conn, chamber_id, "P-01", capacity_units=capacity)
    lot_id = seed_lot(conn, product_id)
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=qty)
    return chamber_id


def test_capacity_utilization_warning_boundaries(conn: sqlite3.Connection) -> None:
    _capacity_chamber(conn, capacity=1000, qty=900)
    plan = planning_capacity.capacity_forecast(conn, days=1, as_of=DAY)["chambers"][0]
    assert plan["daily"][0]["utilization_percent"] == 90.0
    assert plan["warnings"] == []  # exactly 90% is not above 90%
    conn.execute("UPDATE stock SET qty_units = 1000")
    conn.commit()
    plan = planning_capacity.capacity_forecast(conn, days=1, as_of=DAY)["chambers"][0]
    assert plan["warnings"] and "above 90%" in plan["warnings"][0]
    conn.execute("UPDATE stock SET qty_units = 1001")
    conn.commit()
    plan = planning_capacity.capacity_forecast(conn, days=1, as_of=DAY)["chambers"][0]
    assert "over capacity" in plan["warnings"][0]


def test_capacity_uncapacitated_units_kept_separate(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    bulk_id = seed_location(conn, chamber_id, "BULK-1", kind="bulk", capacity_units=0)
    lot_id = seed_lot(conn, product_id)
    seed_stock_row(conn, lot_id=lot_id, location_id=bulk_id, qty=500)
    plan = planning_capacity.capacity_forecast(conn, days=2, as_of=DAY)["chambers"][0]
    assert plan["capacity_units"] == 0
    assert plan["uncapacitated_units"] == 500
    assert plan["daily"][0]["utilization_percent"] is None
    assert plan["warnings"] == []


def test_capacity_inbound_landing_clamped_to_horizon(conn: sqlite3.Connection) -> None:
    chamber_id, customer_id, product_id = warehouse(conn)
    seed_location(conn, chamber_id, "P-01", capacity_units=1000)
    receipt_id = seed_receipt(conn, customer_id, "RCV-FAR", expected_at="2027-03-01T08:00:00Z")
    conn.execute(
        "INSERT INTO receipt_lines (receipt_id, product_id, lot_code, expected_qty, "
        "received_qty, damaged_qty) VALUES (?, ?, 'L1', 100, 30, 10)",
        (receipt_id, product_id),
    )
    conn.commit()
    plan = planning_capacity.capacity_forecast(conn, days=3, as_of=DAY)["chambers"][0]
    # Only the unreceived remainder (100 - 30 - 10) lands, clamped to
    # the last horizon day rather than vanishing.
    assert [day["inbound_units"] for day in plan["daily"]] == [0, 0, 60]
    assert plan["peak_projected_units"] == 60


def test_capacity_inbound_needs_compatible_chamber(conn: sqlite3.Connection) -> None:
    # The product's stated kinds are freezer/blast; with only a
    # chiller on site it has nowhere to land and is labelled excluded.
    chamber_id = seed_chamber(
        conn, "CH-01", kind="chiller", temp_min_milli=0, temp_max_milli=5000, target_milli=3000
    )
    customer_id = seed_customer(conn)
    product_id = seed_product(conn, customer_id)  # frozen
    seed_location(conn, chamber_id, "P-01", capacity_units=1000)
    receipt_id = seed_receipt(conn, customer_id, "RCV-1")
    conn.execute(
        "INSERT INTO receipt_lines (receipt_id, product_id, lot_code, expected_qty) "
        "VALUES (?, ?, 'L1', 100)",
        (receipt_id, product_id),
    )
    conn.commit()
    forecast = planning_capacity.capacity_forecast(conn, days=2, as_of=DAY)
    plan = forecast["chambers"][0]
    assert [day["inbound_units"] for day in plan["daily"]] == [0, 0]
    assert forecast["summary"]["excluded_inbound_units"] == 100
    excluded = forecast["excluded_inbound"][0]
    assert excluded["allowed_chamber_kinds"] == ["freezer", "blast"]
    assert excluded["allowed_chamber_kinds_stated"] is True
    assert "no chamber in this forecast" in excluded["reason"]


def test_capacity_inbound_follows_stated_kinds_and_labels_unstated(
    conn: sqlite3.Connection,
) -> None:
    # A freezer and a chiller; the frozen product's operator stated
    # chiller only (their staging procedure), so its inbound lands
    # in the chiller -- no temperature-class table overrides them.
    freezer_id = seed_chamber(conn, "FZ-01")
    chiller_id = seed_chamber(
        conn, "CH-01", kind="chiller", temp_min_milli=0, temp_max_milli=5000, target_milli=3000
    )
    customer_id = seed_customer(conn)
    staged_id = seed_product(conn, customer_id, "STAGED")
    conn.execute("UPDATE products SET allowed_chamber_kinds = 'chiller' WHERE id = ?", (staged_id,))
    unstated_id = seed_product(conn, customer_id, "UNSTATED")
    conn.execute("UPDATE products SET allowed_chamber_kinds = NULL WHERE id = ?", (unstated_id,))
    seed_location(conn, freezer_id, "F-01", capacity_units=1000)
    seed_location(conn, chiller_id, "C-01", capacity_units=1000)
    receipt_id = seed_receipt(conn, customer_id, "RCV-1")
    conn.executemany(
        "INSERT INTO receipt_lines (receipt_id, product_id, lot_code, expected_qty) "
        "VALUES (?, ?, ?, ?)",
        [(receipt_id, staged_id, "L1", 40), (receipt_id, unstated_id, "L2", 70)],
    )
    conn.commit()
    forecast = planning_capacity.capacity_forecast(conn, days=2, as_of=DAY)
    by_code = {plan["chamber_code"]: plan for plan in forecast["chambers"]}
    assert by_code["CH-01"]["daily"][0]["inbound_units"] == 40
    assert by_code["FZ-01"]["daily"][0]["inbound_units"] == 0
    # The unstated product is projected nowhere and labelled, with
    # its units counted separately rather than hidden.
    assert forecast["summary"]["excluded_inbound_units"] == 70
    excluded = forecast["excluded_inbound"][0]
    assert excluded["sku"] == "UNSTATED"
    assert excluded["units"] == 70
    assert excluded["allowed_chamber_kinds"] == []
    assert excluded["allowed_chamber_kinds_stated"] is False
    assert "not stated" in excluded["reason"]


def test_capacity_outbound_undated_leaves_tomorrow_and_floors_at_zero(
    conn: sqlite3.Connection,
) -> None:
    chamber_id, customer_id, product_id = warehouse(conn)
    location_id = seed_location(conn, chamber_id, "P-01", capacity_units=1000)
    lot_id = seed_lot(conn, product_id)
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=10, reserved=10)
    order_id = seed_order(conn, customer_id, "ORD-1", ship_at="")
    cursor = conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered) VALUES (?, ?, 50)",
        (order_id, product_id),
    )
    conn.execute(
        "INSERT INTO allocations (order_line_id, lot_id, location_id, qty_units, "
        "status, created_at) VALUES (?, ?, ?, 50, 'reserved', ?)",
        (int(cursor.lastrowid or 0), lot_id, location_id, NOW),
    )
    conn.commit()
    plan = planning_capacity.capacity_forecast(conn, days=3, as_of=DAY)["chambers"][0]
    assert [day["outbound_units"] for day in plan["daily"]] == [0, 50, 0]
    # Projection never goes negative even if allocations exceed stock.
    assert [day["projected_units"] for day in plan["daily"]] == [10, 0, 0]
