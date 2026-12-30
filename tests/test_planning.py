"""Planning services: replenishment, slotting, dock, tasks, capacity."""

from __future__ import annotations

import sqlite3

import pytest

from frostline import planning, planning_schedule
from frostline.errors import ValidationError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)

AS_OF = "2026-12-26"
NOW = "2026-12-26T08:00:00Z"
DOCK = {
    "doors": ["D1", "D2"],
    "inbound_minutes": 60,
    "outbound_minutes": 45,
    "day_start": "06:00",
    "day_end": "18:00",
}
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


def add_chamber(conn: sqlite3.Connection, code: str = "FZ-01", kind: str = "freezer") -> int:
    return seed_chamber(conn, code, name=code, kind=kind, now=NOW)


def add_location(
    conn: sqlite3.Connection,
    chamber_id: int,
    code: str,
    *,
    kind: str = "pallet",
    aisle: str = "A",
    rack: str = "01",
    level: str = "1",
    capacity: int = 0,
) -> int:
    return seed_location(
        conn,
        chamber_id,
        code,
        kind=kind,
        aisle=aisle,
        rack=rack,
        level=level,
        capacity_units=capacity,
        now=NOW,
    )


def add_customer(conn: sqlite3.Connection, code: str = "ACME") -> int:
    return seed_customer(conn, code, name=code.title(), now=NOW)


def add_product(
    conn: sqlite3.Connection, customer_id: int, sku: str, temp_class: str = "frozen"
) -> int:
    return seed_product(conn, customer_id, sku, temp_class=temp_class, now=NOW)


def add_stock(
    conn: sqlite3.Connection,
    product_id: int,
    location_id: int,
    qty: int,
    *,
    lot_code: str,
    expiry: str = "2027-06-01",
    reserved: int = 0,
    lot_status: str = "available",
) -> int:
    lot_id = seed_lot(
        conn,
        product_id,
        lot_code,
        expiry_date=expiry,
        received_at="2026-12-01T00:00:00Z",
        status=lot_status,
        now=NOW,
    )
    seed_stock_row(
        conn, lot_id=lot_id, location_id=location_id, qty=qty, reserved=reserved, now=NOW
    )
    return lot_id


def add_picks(conn: sqlite3.Connection, lot_id: int, qty: int, day: str = "2026-12-20") -> None:
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) VALUES ('pick', ?, ?, ?)",
        (lot_id, -qty, f"{day}T10:00:00Z"),
    )


def warehouse(conn: sqlite3.Connection) -> dict[str, int]:
    chamber = add_chamber(conn)
    customer = add_customer(conn)
    return {"chamber": chamber, "customer": customer}


# -- replenishment ----------------------------------------------------


def test_replenishment_fefo_moves_and_uncovered(conn: sqlite3.Connection) -> None:
    ids = warehouse(conn)
    peas = add_product(conn, ids["customer"], "PEAS")
    face = add_location(conn, ids["chamber"], "S-01", kind="shelf", capacity=100)
    pallet = add_location(conn, ids["chamber"], "P-01", aisle="F")
    bulk = add_location(conn, ids["chamber"], "B-01", kind="bulk", aisle="G")
    add_stock(conn, peas, face, 10, lot_code="FACE")
    add_stock(conn, peas, pallet, 30, lot_code="LATE", expiry="2027-09-01", reserved=10)
    add_stock(conn, peas, bulk, 25, lot_code="EARLY", expiry="2027-01-15")
    add_stock(conn, peas, pallet, 50, lot_code="EXPIRED", expiry="2026-12-01")
    conn.commit()

    plan = planning.replenishment_plan(conn, threshold_percent=25, window_days=28, as_of=AS_OF)
    assert plan["summary"]["pick_faces_low"] == 1
    suggestion = plan["suggestions"][0]
    assert suggestion["pick_location_code"] == "S-01"
    assert suggestion["shortfall_units"] == 90
    # FEFO: EARLY first (25), then LATE's unreserved 20; expired excluded.
    assert [(m["lot_code"], m["qty_units"]) for m in suggestion["moves"]] == [
        ("EARLY", 25),
        ("LATE", 20),
    ]
    assert suggestion["suggested_units"] == 45
    assert suggestion["uncovered_units"] == 45


def test_replenishment_threshold_par_and_ordering(conn: sqlite3.Connection) -> None:
    ids = warehouse(conn)
    fast = add_product(conn, ids["customer"], "FAST")
    slow = add_product(conn, ids["customer"], "SLOW")
    full = add_product(conn, ids["customer"], "FULL")
    face_fast = add_location(conn, ids["chamber"], "S-01", kind="shelf", capacity=100)
    face_slow = add_location(conn, ids["chamber"], "S-02", kind="shelf", capacity=0)
    face_full = add_location(conn, ids["chamber"], "S-03", kind="shelf", capacity=100)
    pallet = add_location(conn, ids["chamber"], "P-01", aisle="F")
    lot_fast = add_stock(conn, fast, face_fast, 20, lot_code="F1")
    add_stock(conn, slow, face_slow, 5, lot_code="S1")
    add_stock(conn, full, face_full, 80, lot_code="U1")
    add_stock(conn, fast, pallet, 100, lot_code="F2")
    add_stock(conn, slow, pallet, 100, lot_code="S2")
    add_picks(conn, lot_fast, 280)  # 10/day over the 28-day window
    conn.commit()

    # Without a par level the uncapacitated SLOW face is skipped.
    plan = planning.replenishment_plan(conn, threshold_percent=25, window_days=28, as_of=AS_OF)
    assert [s["sku"] for s in plan["suggestions"]] == ["FAST"]
    assert plan["suggestions"][0]["days_of_cover"] == 2.0

    plan = planning.replenishment_plan(
        conn, threshold_percent=25, window_days=28, as_of=AS_OF, par_level=100
    )
    assert [s["sku"] for s in plan["suggestions"]] == ["FAST", "SLOW"]
    assert plan["suggestions"][1]["days_of_cover"] is None
    assert plan["suggestions"][1]["target_units"] == 100


def test_replenishment_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        planning.replenishment_plan(conn, threshold_percent=101, window_days=28)
    with pytest.raises(ValidationError):
        planning.replenishment_plan(conn, threshold_percent=25, par_level=0, window_days=28)
    with pytest.raises(ValidationError):
        planning.replenishment_plan(conn, threshold_percent=25, window_days=0)


def test_planning_policy_values_must_be_stated(conn: sqlite3.Connection) -> None:
    # Threshold, pick-rate window, velocity window, and prime aisles
    # are operator/site planning policy; none is built in.
    with pytest.raises(TypeError):
        planning.replenishment_plan(conn, window_days=28)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        planning.replenishment_plan(conn, threshold_percent=25)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        planning.slotting_analysis(conn, prime_aisles=2)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        planning.slotting_analysis(conn, window_days=90)  # type: ignore[call-arg]


# -- slotting ----------------------------------------------------------


def test_label_number_and_distance() -> None:
    assert planning.location_distance("A", "01", "1") < planning.location_distance("F", "01", "1")
    assert planning.location_distance("2", "03", "2") == 2 * 100 + 2 * 10 + 3
    assert planning.location_distance("AA", "1", "1") > planning.location_distance("Z", "1", "1")
    # Unparseable labels are distant, never prime.
    assert planning.location_distance("", "", "") > planning.location_distance("Z", "99", "9")


def test_slotting_classes_and_relocations(conn: sqlite3.Connection) -> None:
    ids = warehouse(conn)
    fast = add_product(conn, ids["customer"], "FAST")
    mid = add_product(conn, ids["customer"], "MID")
    slow = add_product(conn, ids["customer"], "SLOW")
    prime_shelf = add_location(conn, ids["chamber"], "A-01-1", kind="shelf", capacity=100)
    prime_free = add_location(
        conn, ids["chamber"], "A-02-1", kind="shelf", aisle="A", rack="02", capacity=100
    )
    far_pallet = add_location(conn, ids["chamber"], "F-01-1", aisle="F", capacity=500)
    far_free = add_location(conn, ids["chamber"], "G-01-1", aisle="G", capacity=500)
    lot_fast = add_stock(conn, fast, far_pallet, 60, lot_code="F1")
    lot_mid = add_stock(conn, mid, prime_shelf, 10, lot_code="M1")
    lot_slow = add_stock(conn, slow, prime_shelf, 30, lot_code="S1")
    add_picks(conn, lot_fast, 800)
    add_picks(conn, lot_mid, 150)
    add_picks(conn, lot_slow, 50)
    conn.commit()
    assert prime_free and far_free

    analysis = planning.slotting_analysis(conn, window_days=90, as_of=AS_OF, prime_aisles=2)
    classes = {p["sku"]: p["velocity_class"] for p in analysis["products"]}
    assert classes == {"FAST": "A", "MID": "B", "SLOW": "C"}
    by_sku = {s["sku"]: s for s in analysis["suggestions"]}
    assert set(by_sku) == {"FAST", "SLOW"}  # B-class MID is left alone
    assert by_sku["FAST"]["from_location_code"] == "F-01-1"
    # A-01-1 has exactly 60 free units and is the closest prime slot.
    assert by_sku["FAST"]["to_location_code"] == "A-01-1"
    assert by_sku["SLOW"]["from_location_code"] == "A-01-1"
    assert by_sku["SLOW"]["to_location_code"] == "G-01-1"
    assert analysis["summary"]["relocations_with_destination"] == 2


def test_slotting_no_destination_is_reported(conn: sqlite3.Connection) -> None:
    ids = warehouse(conn)
    fast = add_product(conn, ids["customer"], "FAST")
    far = add_location(conn, ids["chamber"], "F-01-1", aisle="F", capacity=500)
    lot = add_stock(conn, fast, far, 60, lot_code="F1")
    add_picks(conn, lot, 100)
    conn.commit()

    analysis = planning.slotting_analysis(conn, window_days=90, prime_aisles=2, as_of=AS_OF)
    assert len(analysis["suggestions"]) == 1
    assert analysis["suggestions"][0]["to_location_code"] is None
    assert "no suitable destination" in analysis["suggestions"][0]["reason"]


# -- dock scheduling ----------------------------------------------------


def add_receipt(
    conn: sqlite3.Connection,
    customer_id: int,
    reference: str,
    *,
    status: str = "expected",
    expected_at: str = "",
    dock_door: str = "",
    expected_qty: int = 10,
    product_id: int | None = None,
) -> None:
    cursor = conn.execute(
        "INSERT INTO receipts (customer_id, reference, status, expected_at, dock_door, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (customer_id, reference, status, expected_at, dock_door, NOW),
    )
    if product_id is not None:
        conn.execute(
            "INSERT INTO receipt_lines (receipt_id, product_id, lot_code, expected_qty) "
            "VALUES (?, ?, 'L1', ?)",
            (int(cursor.lastrowid or 0), product_id, expected_qty),
        )


def add_order(
    conn: sqlite3.Connection,
    customer_id: int,
    reference: str,
    *,
    status: str = "confirmed",
    ship_at: str = "",
    priority: int = 0,
) -> int:
    cursor = conn.execute(
        "INSERT INTO orders (customer_id, reference, status, requested_ship_at, priority, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (customer_id, reference, status, ship_at, priority, NOW),
    )
    return int(cursor.lastrowid or 0)


def test_dock_schedule_delays_conflicts_and_unscheduled(conn: sqlite3.Connection) -> None:
    ids = warehouse(conn)
    peas = add_product(conn, ids["customer"], "PEAS")
    add_receipt(
        conn,
        ids["customer"],
        "RCV-1",
        expected_at="2026-12-27T08:00:00Z",
        product_id=peas,
        expected_qty=40,
    )
    add_receipt(
        conn,
        ids["customer"],
        "RCV-2",
        expected_at="2026-12-27T09:30:00Z",
        dock_door="D2",
        product_id=peas,
    )
    add_order(conn, ids["customer"], "ORD-1", ship_at="2026-12-27T08:15:00Z")
    add_order(conn, ids["customer"], "ORD-LATE", ship_at="2026-12-27T17:45:00Z")
    add_receipt(conn, ids["customer"], "RCV-UNDATED")
    add_order(conn, ids["customer"], "ORD-UNDATED")
    conn.commit()

    schedule = planning_schedule.dock_schedule(conn, day="2026-12-27", **DOCK)
    by_ref = {item["reference"]: item for item in schedule["assignments"]}
    assert by_ref["RCV-1"]["door"] == "D1"
    assert by_ref["RCV-1"]["starts_at"] == "2026-12-27T08:00:00Z"
    assert by_ref["RCV-1"]["units"] == 40
    # ORD-1 takes the free door at its requested time.
    assert by_ref["ORD-1"]["door"] == "D2"
    assert by_ref["ORD-1"]["delayed_minutes"] == 0
    assert by_ref["RCV-2"]["door"] == "D2"  # preferred door honoured
    assert [c["reference"] for c in schedule["conflicts"]] == ["ORD-LATE"]
    assert schedule["summary"]["unscheduled_receipts"] == 1
    assert schedule["summary"]["unscheduled_orders"] == 1


def test_dock_schedule_single_door_delays_instead_of_overlapping(
    conn: sqlite3.Connection,
) -> None:
    ids = warehouse(conn)
    add_receipt(conn, ids["customer"], "RCV-1", expected_at="2026-12-27T08:00:00Z")
    add_receipt(conn, ids["customer"], "RCV-2", expected_at="2026-12-27T08:30:00Z")
    conn.commit()

    schedule = planning_schedule.dock_schedule(conn, day="2026-12-27", **{**DOCK, "doors": 1})
    by_ref = {item["reference"]: item for item in schedule["assignments"]}
    assert by_ref["RCV-2"]["starts_at"] == "2026-12-27T09:00:00Z"
    assert by_ref["RCV-2"]["delayed_minutes"] == 30
    assert schedule["summary"]["delayed"] == 1


def test_dock_schedule_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        planning_schedule.dock_schedule(conn, **{**DOCK, "doors": 0})
    with pytest.raises(ValidationError):
        planning_schedule.dock_schedule(conn, **{**DOCK, "doors": ["D1", "D1"]})
    with pytest.raises(ValidationError):
        planning_schedule.dock_schedule(conn, **{**DOCK, "day_start": "18:00", "day_end": "06:00"})
    with pytest.raises(ValidationError):
        planning_schedule.dock_schedule(conn, **{**DOCK, "day_start": "morning"})


# -- task queue ----------------------------------------------------------


def test_task_queue_scores_order_and_summary(conn: sqlite3.Connection) -> None:
    ids = warehouse(conn)
    peas = add_product(conn, ids["customer"], "PEAS")
    shelf = add_location(conn, ids["chamber"], "S-01", kind="shelf", capacity=100)
    add_stock(conn, peas, shelf, 10, lot_code="OLD", expiry="2026-12-20")
    sensor = conn.execute(
        "INSERT INTO sensors (chamber_id, code, created_at) VALUES (?, 'SEN-1', ?)",
        (ids["chamber"], NOW),
    ).lastrowid
    conn.execute(
        "INSERT INTO excursions (chamber_id, sensor_id, started_at, peak_milli, "
        "direction, severity, status) VALUES (?, ?, '2026-12-26T02:00:00Z', -10000, "
        "'above', 'critical', 'open')",
        (ids["chamber"], sensor),
    )
    add_receipt(conn, ids["customer"], "RCV-1", status="arrived", product_id=peas)
    add_order(conn, ids["customer"], "ORD-PACKED", status="packed")
    add_order(conn, ids["customer"], "ORD-1", ship_at="2026-12-26T07:00:00Z", priority=3)
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, due_at, total_cents, "
        "paid_cents, created_at) VALUES (?, 'INV-1', 'issued', '2026-12-01', 5000, 1000, ?)",
        (ids["customer"], NOW),
    )
    conn.commit()

    queue = planning_schedule.task_queue(
        conn, as_of=NOW, count_due_days=30, expiry_within_days=14, minutes=TASK_MINUTES
    )
    types = [task["type"] for task in queue["tasks"]]
    assert types[0] == "excursion"
    assert queue["tasks"][0]["priority_score"] == 100 + 30 + 6  # critical, 6h old
    assert "expiry_sweep" in types
    assert "receipt" in types
    assert "order_ship" in types
    assert "invoice_overdue" in types
    assert "count" in types  # S-01 stocked, never counted
    pick = next(task for task in queue["tasks"] if task["reference"] == "ORD-1")
    assert pick["priority_score"] == 60 + 6 + 15  # priority 3, ship time passed
    scores = [task["priority_score"] for task in queue["tasks"]]
    assert scores == sorted(scores, reverse=True)
    assert queue["summary"]["tasks"] == len(queue["tasks"])
    assert queue["summary"]["estimated_minutes"] == sum(
        task["estimated_minutes"] for task in queue["tasks"]
    )

    custom = planning_schedule.task_queue(
        conn,
        as_of=NOW,
        count_due_days=30,
        expiry_within_days=14,
        minutes={**TASK_MINUTES, "excursion": 5},
    )
    assert custom["tasks"][0]["estimated_minutes"] == 5


def test_task_queue_empty_warehouse(conn: sqlite3.Connection) -> None:
    queue = planning_schedule.task_queue(
        conn, as_of=NOW, count_due_days=30, expiry_within_days=14, minutes=TASK_MINUTES
    )
    assert queue["tasks"] == []
    assert queue["summary"]["estimated_minutes"] == 0


# -- capacity forecast ----------------------------------------------------


def test_capacity_forecast_projection_and_warnings(conn: sqlite3.Connection) -> None:
    ids = warehouse(conn)
    peas = add_product(conn, ids["customer"], "PEAS")
    pallet = add_location(conn, ids["chamber"], "P-01", aisle="F", capacity=100)
    bulk = add_location(conn, ids["chamber"], "B-01", kind="bulk", aisle="G", capacity=0)
    lot = add_stock(conn, peas, pallet, 80, lot_code="L1", reserved=30)
    add_stock(conn, peas, bulk, 10, lot_code="L2")
    # Inbound: 50 frozen units expected tomorrow.
    add_receipt(
        conn,
        ids["customer"],
        "RCV-1",
        expected_at="2026-12-27T08:00:00Z",
        product_id=peas,
        expected_qty=50,
    )
    # Outbound: 30 reserved units shipping on day 3.
    order_id = add_order(conn, ids["customer"], "ORD-1", ship_at="2026-12-28T09:00:00Z")
    line_id = conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered) VALUES (?, ?, 30)",
        (order_id, peas),
    ).lastrowid
    conn.execute(
        "INSERT INTO allocations (order_line_id, lot_id, location_id, qty_units, "
        "status, created_at) VALUES (?, ?, ?, 30, 'reserved', ?)",
        (line_id, lot, pallet, NOW),
    )
    conn.commit()

    forecast = planning_schedule.capacity_forecast(conn, days=4, as_of=AS_OF)
    chamber = forecast["chambers"][0]
    assert chamber["capacity_units"] == 100
    assert chamber["current_units"] == 90
    assert chamber["uncapacitated_units"] == 10
    daily = chamber["daily"]
    assert [day["projected_units"] for day in daily] == [90, 140, 110, 110]
    assert daily[1]["inbound_units"] == 50
    assert daily[2]["outbound_units"] == 30
    assert daily[1]["utilization_percent"] == 140.0
    assert any("over capacity" in warning for warning in chamber["warnings"])
    assert chamber["peak_projected_units"] == 140


def test_capacity_forecast_chamber_filter_and_validation(conn: sqlite3.Connection) -> None:
    warehouse(conn)
    conn.commit()
    forecast = planning_schedule.capacity_forecast(conn, days=2, as_of=AS_OF, chamber_code="fz-01")
    assert [c["chamber_code"] for c in forecast["chambers"]] == ["FZ-01"]
    with pytest.raises(ValidationError):
        planning_schedule.capacity_forecast(conn, days=2, chamber_code="NOPE")
    with pytest.raises(ValidationError):
        planning_schedule.capacity_forecast(conn, days=0)
