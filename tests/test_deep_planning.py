"""Deep edge-case tests for replenishment, slotting, and dock planning.

Round-4 test-density unit: boundary values and empty/degenerate
states, each test pinning one distinct behavior with exact numbers.
Task-queue and capacity tests live in test_deep_tasks_capacity.py;
monitoring tests in test_deep_monitoring.py.
"""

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
    seed_order,
    seed_product,
    seed_receipt,
    seed_stock_row,
)

DAY = "2026-12-26"
NOW = "2026-12-26T12:00:00Z"


def dock(conn: sqlite3.Connection, **kwargs: object) -> dict:
    """Dock schedule under this site's stated planning policy.

    Doors, appointment minutes, and day bounds are operator choices
    with no built-in values; tests state two doors, 60/45 minutes,
    and 06:00-18:00 unless a case names its own.
    """
    policy: dict[str, object] = {
        "day": DAY,
        "doors": 2,
        "inbound_minutes": 60,
        "outbound_minutes": 45,
        "day_start": "06:00",
        "day_end": "18:00",
    }
    policy.update(kwargs)
    return planning_schedule.dock_schedule(conn, **policy)  # type: ignore[arg-type]


def warehouse(conn: sqlite3.Connection) -> tuple[int, int, int]:
    """(chamber_id, customer_id, product_id) for a frozen product."""
    chamber_id = seed_chamber(conn)
    customer_id = seed_customer(conn)
    product_id = seed_product(conn, customer_id)
    return chamber_id, customer_id, product_id


def shelf_with(
    conn: sqlite3.Connection,
    chamber_id: int,
    product_id: int,
    *,
    code: str = "S-01",
    capacity: int = 100,
    qty: int = 25,
    status: str = "active",
    lot_code: str = "LOT-S",
) -> int:
    location_id = seed_location(
        conn, chamber_id, code, kind="shelf", capacity_units=capacity, status=status
    )
    lot_id = seed_lot(conn, product_id, lot_code)
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=qty)
    return location_id


def reserve_with(
    conn: sqlite3.Connection,
    chamber_id: int,
    product_id: int,
    *,
    code: str = "P-01",
    qty: int = 200,
    reserved: int = 0,
    expiry: str = "",
    received_at: str = "",
    lot_code: str = "LOT-P",
    kind: str = "pallet",
    status: str = "active",
) -> int:
    location_id = seed_location(conn, chamber_id, code, kind=kind, status=status)
    lot_id = seed_lot(conn, product_id, lot_code, expiry_date=expiry, received_at=received_at)
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=qty, reserved=reserved)
    return location_id


# -- replenishment ------------------------------------------------------


def test_replenishment_empty_warehouse(conn: sqlite3.Connection) -> None:
    plan = planning.replenishment_plan(conn, threshold_percent=25, window_days=28, as_of=DAY)
    assert plan["suggestions"] == []
    assert plan["summary"] == {
        "pick_faces_low": 0,
        "moves": 0,
        "units_to_move": 0,
        "uncovered_units": 0,
    }


def test_replenishment_exactly_at_threshold_is_low(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, qty=25)
    reserve_with(conn, chamber_id, product_id)
    plan = planning.replenishment_plan(conn, threshold_percent=25, window_days=28, as_of=DAY)
    assert len(plan["suggestions"]) == 1
    assert plan["suggestions"][0]["shortfall_units"] == 75
    assert plan["suggestions"][0]["suggested_units"] == 75


def test_replenishment_one_unit_above_threshold_is_not_low(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, qty=26)
    plan = planning.replenishment_plan(conn, threshold_percent=25, window_days=28, as_of=DAY)
    assert plan["suggestions"] == []


def test_replenishment_full_face_at_threshold_100_has_zero_shortfall(
    conn: sqlite3.Connection,
) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, qty=100)
    plan = planning.replenishment_plan(conn, threshold_percent=100, window_days=28, as_of=DAY)
    assert len(plan["suggestions"]) == 1
    suggestion = plan["suggestions"][0]
    assert suggestion["shortfall_units"] == 0
    assert suggestion["moves"] == []
    assert suggestion["uncovered_units"] == 0


def test_replenishment_threshold_zero_never_flags_stocked_face(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, qty=1)
    plan = planning.replenishment_plan(conn, threshold_percent=0, window_days=28, as_of=DAY)
    assert plan["suggestions"] == []


def test_replenishment_uncapacitated_shelf_needs_par_level(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, capacity=0, qty=10)
    reserve_with(conn, chamber_id, product_id)
    plan = planning.replenishment_plan(conn, threshold_percent=25, window_days=28, as_of=DAY)
    assert plan["suggestions"] == []
    plan = planning.replenishment_plan(
        conn, threshold_percent=25, par_level=40, window_days=28, as_of=DAY
    )
    assert plan["suggestions"][0]["target_units"] == 40
    assert plan["suggestions"][0]["shortfall_units"] == 30


def test_replenishment_empty_shelf_is_not_planned(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, qty=0)
    reserve_with(conn, chamber_id, product_id)
    plan = planning.replenishment_plan(conn, threshold_percent=25, window_days=28, as_of=DAY)
    assert plan["suggestions"] == []


def test_replenishment_blocked_shelf_and_blocked_reserve_are_skipped(
    conn: sqlite3.Connection,
) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, qty=10)
    shelf_with(conn, chamber_id, product_id, code="S-02", qty=10, status="blocked", lot_code="L2")
    reserve_with(conn, chamber_id, product_id, qty=500, status="blocked")
    plan = planning.replenishment_plan(conn, threshold_percent=25, window_days=28, as_of=DAY)
    assert [s["pick_location_code"] for s in plan["suggestions"]] == ["S-01"]
    assert plan["suggestions"][0]["uncovered_units"] == 90
    assert plan["suggestions"][0]["moves"] == []


def test_replenishment_reserved_reserve_units_are_not_promised(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, qty=10)
    reserve_with(conn, chamber_id, product_id, qty=100, reserved=70)
    plan = planning.replenishment_plan(conn, threshold_percent=25, window_days=28, as_of=DAY)
    suggestion = plan["suggestions"][0]
    assert suggestion["suggested_units"] == 30
    assert suggestion["uncovered_units"] == 60


def test_replenishment_expiry_boundary_today_counts_yesterday_does_not(
    conn: sqlite3.Connection,
) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, qty=10)
    reserve_with(conn, chamber_id, product_id, qty=40, expiry="2026-12-25", lot_code="OLD")
    reserve_with(conn, chamber_id, product_id, code="P-02", qty=40, expiry=DAY, lot_code="TODAY")
    plan = planning.replenishment_plan(conn, threshold_percent=25, window_days=28, as_of=DAY)
    suggestion = plan["suggestions"][0]
    assert [move["lot_code"] for move in suggestion["moves"]] == ["TODAY"]
    assert suggestion["uncovered_units"] == 50


def test_replenishment_same_expiry_orders_by_received_at(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, qty=10)
    reserve_with(
        conn,
        chamber_id,
        product_id,
        qty=50,
        expiry="2027-06-01",
        received_at="2026-12-20T00:00:00Z",
        lot_code="LATER",
    )
    reserve_with(
        conn,
        chamber_id,
        product_id,
        code="P-02",
        qty=50,
        expiry="2027-06-01",
        received_at="2026-12-01T00:00:00Z",
        lot_code="EARLIER",
    )
    plan = planning.replenishment_plan(conn, threshold_percent=25, window_days=28, as_of=DAY)
    moves = plan["suggestions"][0]["moves"]
    assert [(m["lot_code"], m["qty_units"]) for m in moves] == [("EARLIER", 50), ("LATER", 40)]


def test_replenishment_chamber_filter_is_case_insensitive(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, qty=10)
    other_id = seed_chamber(
        conn, "CH-01", kind="chiller", temp_min_milli=0, temp_max_milli=5000, target_milli=3000
    )
    shelf_with(conn, other_id, product_id, code="S-09", qty=10, lot_code="L9")
    plan = planning.replenishment_plan(
        conn, threshold_percent=25, window_days=28, chamber_code="fz-01", as_of=DAY
    )
    assert [s["chamber_code"] for s in plan["suggestions"]] == ["FZ-01"]


def test_replenishment_limit_truncates_summary_too(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    for index in range(3):
        shelf_with(conn, chamber_id, product_id, code=f"S-0{index}", qty=10, lot_code=f"L{index}")
    plan = planning.replenishment_plan(
        conn, threshold_percent=25, window_days=28, as_of=DAY, limit=2
    )
    assert len(plan["suggestions"]) == 2
    assert plan["summary"]["pick_faces_low"] == 2


def test_replenishment_pick_rate_window_boundaries(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    shelf_with(conn, chamber_id, product_id, qty=25)
    lot_id = seed_lot(conn, product_id, "LOT-PICK")
    # Window is the 28 days ending 2026-12-26, so it starts 2026-11-29.
    for qty, day in ((-280, "2026-11-28"), (-56, "2026-11-29")):
        conn.execute(
            "INSERT INTO movements (kind, lot_id, qty_units, created_at) VALUES ('pick', ?, ?, ?)",
            (lot_id, qty, f"{day}T08:00:00Z"),
        )
    conn.commit()
    plan = planning.replenishment_plan(conn, threshold_percent=25, as_of=DAY, window_days=28)
    suggestion = plan["suggestions"][0]
    assert suggestion["pick_rate_per_day"] == 2.0
    assert suggestion["days_of_cover"] == 12.5


def test_replenishment_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="threshold percent"):
        planning.replenishment_plan(conn, threshold_percent=101, window_days=28)
    with pytest.raises(ValidationError, match="threshold percent"):
        planning.replenishment_plan(conn, threshold_percent=-1, window_days=28)
    with pytest.raises(ValidationError, match="par level"):
        planning.replenishment_plan(conn, threshold_percent=25, par_level=0, window_days=28)
    with pytest.raises(ValidationError, match="window days"):
        planning.replenishment_plan(conn, threshold_percent=25, window_days=0)
    with pytest.raises(ValidationError, match="limit"):
        planning.replenishment_plan(conn, threshold_percent=25, window_days=28, limit=0)


# -- slotting -----------------------------------------------------------


def test_location_distance_letter_aisles_and_fallbacks() -> None:
    assert planning.location_distance("A", "1", "1") == 111
    assert planning.location_distance("AA", "1", "1") == 2711
    assert planning.location_distance("12", "3", "2") == 1223
    # Unparseable labels score as distant, never as prime; single
    # letters are letter labels (x=24, y=25), not fallbacks.
    assert planning.location_distance("", "", "") == 99 * 100 + 9 * 10 + 99
    assert planning.location_distance("dock-side", "x", "y") == 99 * 100 + 25 * 10 + 24
    assert planning.location_distance("A-3", "R2", "L1") == 3 * 100 + 1 * 10 + 2


def test_slotting_empty_warehouse(conn: sqlite3.Connection) -> None:
    result = planning.slotting_analysis(conn, window_days=90, prime_aisles=2, as_of=DAY)
    assert result["products"] == []
    assert result["summary"]["products_classified"] == 0
    assert result["summary"]["relocations_suggested"] == 0


def test_slotting_no_picks_means_everything_is_c_class(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    prime = seed_location(conn, chamber_id, "A-01", kind="shelf", aisle="A", rack="1", level="1")
    far = seed_location(conn, chamber_id, "Z-01", kind="shelf", aisle="Z", rack="1", level="1")
    lot_id = seed_lot(conn, product_id)
    seed_stock_row(conn, lot_id=lot_id, location_id=prime, qty=10)
    seed_stock_row(conn, lot_id=lot_id, location_id=far, qty=10)
    result = planning.slotting_analysis(conn, window_days=90, prime_aisles=2, as_of=DAY)
    assert result["products"][0]["velocity_class"] == "C"
    assert [s["from_location_code"] for s in result["suggestions"]] == ["A-01"]


def _picked_product(conn: sqlite3.Connection, customer_id: int, sku: str, picks: int) -> int:
    product_id = seed_product(conn, customer_id, sku)
    lot_id = seed_lot(conn, product_id, f"LOT-{sku}")
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
        "VALUES ('pick', ?, ?, '2026-12-20T08:00:00Z')",
        (lot_id, -picks),
    )
    conn.commit()
    return product_id


def test_slotting_pareto_boundaries_and_b_class_left_alone(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    customer_id = seed_customer(conn)
    # 80/15/5 of 100 picks: A starts at 0% cumulative, B at exactly
    # 80%, C at exactly 95% -- the boundary products fall to B and C.
    fast = _picked_product(conn, customer_id, "FAST", 80)
    mid = _picked_product(conn, customer_id, "MID", 15)
    slow = _picked_product(conn, customer_id, "SLOW", 5)
    prime = seed_location(conn, chamber_id, "A-01", kind="shelf", aisle="A", rack="1", level="1")
    far = seed_location(conn, chamber_id, "Z-01", kind="shelf", aisle="Z", rack="1", level="1")
    for product_id, location_id in ((fast, prime), (mid, far), (slow, far)):
        lot_id = seed_lot(conn, product_id, f"STOCK-{product_id}")
        seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=10)
    result = planning.slotting_analysis(conn, window_days=90, prime_aisles=2, as_of=DAY)
    classes = {p["sku"]: p["velocity_class"] for p in result["products"]}
    assert classes == {"FAST": "A", "MID": "B", "SLOW": "C"}
    # A already in prime, B left alone, C already far: nothing to move.
    assert result["suggestions"] == []


def test_slotting_fully_reserved_position_is_skipped(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    prime = seed_location(conn, chamber_id, "A-01", kind="shelf", aisle="A", rack="1", level="1")
    lot_id = seed_lot(conn, product_id)
    seed_stock_row(conn, lot_id=lot_id, location_id=prime, qty=10, reserved=10)
    result = planning.slotting_analysis(conn, window_days=90, prime_aisles=2, as_of=DAY)
    assert result["suggestions"] == []


def test_slotting_destination_capacity_exact_fit_and_one_over(conn: sqlite3.Connection) -> None:
    chamber_id, _customer, product_id = warehouse(conn)
    prime = seed_location(
        conn,
        chamber_id,
        "A-01",
        kind="shelf",
        aisle="A",
        rack="1",
        level="1",
        capacity_units=50,
    )
    far = seed_location(
        conn,
        chamber_id,
        "Z-01",
        kind="shelf",
        aisle="Z",
        rack="1",
        level="1",
        capacity_units=10,
    )
    lot_id = seed_lot(conn, product_id)
    seed_stock_row(conn, lot_id=lot_id, location_id=prime, qty=10)
    seed_stock_row(conn, lot_id=lot_id, location_id=far, qty=1)
    # Far slot has 9 free; the C-class prime position holds 10.
    result = planning.slotting_analysis(conn, window_days=90, prime_aisles=2, as_of=DAY)
    assert result["suggestions"][0]["to_location_code"] is None
    assert "no suitable destination" in result["suggestions"][0]["reason"]
    conn.execute("UPDATE locations SET capacity_units = 11 WHERE id = ?", (far,))
    conn.commit()
    result = planning.slotting_analysis(conn, window_days=90, prime_aisles=2, as_of=DAY)
    assert result["suggestions"][0]["to_location_code"] == "Z-01"
    assert result["suggestions"][0]["destination"]["free_units"] == 10


def test_slotting_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="window days"):
        planning.slotting_analysis(conn, window_days=0, prime_aisles=2)
    with pytest.raises(ValidationError, match="prime aisles"):
        planning.slotting_analysis(conn, window_days=90, prime_aisles=0)
    with pytest.raises(ValidationError, match="limit"):
        planning.slotting_analysis(conn, window_days=90, prime_aisles=2, limit=0)


# -- dock scheduling ------------------------------------------------------


def test_dock_empty_day(conn: sqlite3.Connection) -> None:
    result = dock(conn)
    assert result["doors"] == ["D1", "D2"]
    assert result["assignments"] == []
    assert result["summary"]["appointments"] == 0


def test_dock_door_codes_normalized_and_validated(conn: sqlite3.Connection) -> None:
    result = dock(conn, doors=[" d3 ", "D1"])
    assert result["doors"] == ["D3", "D1"]
    with pytest.raises(ValidationError, match="unique"):
        dock(conn, doors=["D1", "d1"])
    with pytest.raises(ValidationError, match="at least one"):
        dock(conn, doors=[])
    with pytest.raises(ValidationError, match="doors"):
        dock(conn, doors=0)


def test_dock_day_window_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="after day start"):
        dock(conn, day_start="18:00", day_end="18:00")
    with pytest.raises(ValidationError, match="day start"):
        dock(conn, day_start="dawn")
    with pytest.raises(ValidationError, match="inbound minutes"):
        dock(conn, inbound_minutes=0)


def test_dock_appointment_before_opening_starts_at_opening(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_receipt(conn, customer_id, "RCV-EARLY", expected_at=f"{DAY}T04:30:00Z")
    result = dock(conn)
    assignment = result["assignments"][0]
    assert assignment["starts_at"] == f"{DAY}T06:00:00Z"
    assert assignment["delayed_minutes"] == 0


def test_dock_finish_exactly_at_close_is_allowed(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_receipt(conn, customer_id, "RCV-OK", expected_at=f"{DAY}T17:00:00Z")
    seed_receipt(conn, customer_id, "RCV-LATE", expected_at=f"{DAY}T17:01:00Z")
    result = dock(conn, doors=1, inbound_minutes=60)
    assert [a["reference"] for a in result["assignments"]] == ["RCV-OK"]
    assert result["assignments"][0]["ends_at"] == f"{DAY}T18:00:00Z"
    assert [c["reference"] for c in result["conflicts"]] == ["RCV-LATE"]
    assert "no door can finish" in result["conflicts"][0]["reason"]


def test_dock_busy_preferred_door_falls_back_to_free_door(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_receipt(conn, customer_id, "RCV-1", expected_at=f"{DAY}T08:00:00Z", dock_door="D2")
    seed_receipt(conn, customer_id, "RCV-2", expected_at=f"{DAY}T08:30:00Z", dock_door="D2")
    result = dock(conn, doors=2, inbound_minutes=60)
    by_ref = {a["reference"]: a for a in result["assignments"]}
    assert by_ref["RCV-1"]["door"] == "D2"
    # D2 is busy until 09:00; the second truck takes D1 on time rather
    # than waiting for its preferred door.
    assert by_ref["RCV-2"]["door"] == "D1"
    assert by_ref["RCV-2"]["delayed_minutes"] == 0


def test_dock_unscheduled_and_finished_work_is_counted_separately(
    conn: sqlite3.Connection,
) -> None:
    customer_id = seed_customer(conn)
    seed_receipt(conn, customer_id, "RCV-UNDATED", expected_at="")
    seed_receipt(conn, customer_id, "RCV-TOMORROW", expected_at="2026-12-27T08:00:00Z")
    seed_receipt(conn, customer_id, "RCV-DONE", status="completed")
    seed_order(conn, customer_id, "ORD-UNDATED", ship_at="")
    seed_order(conn, customer_id, "ORD-DRAFT", status="draft")
    result = dock(conn)
    assert result["summary"]["appointments"] == 0
    assert result["summary"]["unscheduled_receipts"] == 2
    assert result["summary"]["unscheduled_orders"] == 1


def test_dock_inbound_before_outbound_at_same_time(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_order(conn, customer_id, "ORD-1", ship_at=f"{DAY}T08:00:00Z")
    seed_receipt(conn, customer_id, "RCV-1", expected_at=f"{DAY}T08:00:00Z")
    result = dock(conn, doors=1)
    assert [a["reference"] for a in result["assignments"]] == ["RCV-1", "ORD-1"]
    assert result["assignments"][1]["delayed_minutes"] == 60
