"""Picking waves: membership, release, merged picking, completion."""

from __future__ import annotations

import sqlite3

import pytest

from frostline import orders, orders_fulfilment, waves, waves_reports
from frostline.errors import ConflictError, DatabaseError, NotFoundError, StateError
from frostline.labour_schema import apply_labour_schema
from frostline.waves_schema import apply_waves_schema

TS = "2026-12-01T08:00:00Z"


@pytest.fixture()
def wh(conn: sqlite3.Connection) -> sqlite3.Connection:
    """Two freezer locations, one customer, one product, two lots."""
    apply_waves_schema(conn)
    conn.execute(
        "INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES (1, 'FZ-01', 'Freezer 1', 'freezer', "
        "-25000, -18000, -21000, ?)",
        (TS,),
    )
    for loc_id, code, aisle, rack in ((1, "FZ-A01-1", "A", "01"), (2, "FZ-A02-1", "A", "02")):
        conn.execute(
            "INSERT INTO locations (id, chamber_id, code, aisle, rack, level, "
            "capacity_units, created_at) VALUES (?, 1, ?, ?, ?, '1', 1000, ?)",
            (loc_id, code, aisle, rack, TS),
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
    # FEFO: LOT-EARLY expires first but sits in the second location.
    for lot_id, lot_code, expiry, location_id, qty in (
        (1, "LOT-EARLY", "2027-01-15", 2, 10),
        (2, "LOT-LATE", "2027-06-15", 1, 10),
    ):
        conn.execute(
            "INSERT INTO lots (id, product_id, lot_code, expiry_date, received_at, "
            "status, created_at) VALUES (?, 1, ?, ?, ?, 'available', ?)",
            (lot_id, lot_code, expiry, TS, TS),
        )
        conn.execute(
            "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, "
            "updated_at) VALUES (?, ?, ?, 0, ?)",
            (lot_id, location_id, qty, TS),
        )
    conn.commit()
    return conn


def make_order(conn: sqlite3.Connection, reference: str, qty: int) -> None:
    orders.create_order(conn, customer_code="ACME", reference=reference, lines=[("PEAS-1KG", qty)])


def member(wave: dict, reference: str) -> dict:
    return next(m for m in wave["orders"] if m["order_reference"] == reference)


def test_missing_schema_is_typed(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS wave_orders")
    conn.execute("DROP TABLE IF EXISTS picking_waves")
    conn.commit()
    with pytest.raises(DatabaseError):
        waves.create_wave(conn)


def test_create_wave_validates_chamber(wh: sqlite3.Connection) -> None:
    wave = waves.create_wave(wh, zone="freezer", chamber_code="FZ-01")
    assert wave["number"].startswith("WAVE-")
    assert wave["status"] == "planned"
    with pytest.raises(NotFoundError):
        waves.create_wave(wh, chamber_code="NOPE-99")


def test_order_in_one_open_wave_only(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 3)
    first = waves.create_wave(wh)
    second = waves.create_wave(wh)
    waves.add_order(wh, first["number"], "ORD-1")
    with pytest.raises(ConflictError, match=first["number"]):
        waves.add_order(wh, second["number"], "ORD-1")
    # Removing frees the order for the other wave.
    waves.remove_order(wh, first["number"], "ORD-1", reason="replan")
    waves.add_order(wh, second["number"], "ORD-1")
    assert member(waves.get_wave(wh, second["number"]), "ORD-1")["status"] == "pending"


def test_add_rejects_picking_order_and_released_wave(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 3)
    make_order(wh, "ORD-2", 2)
    orders.confirm_order(wh, "ORD-2")
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    waves.release_wave(wh, wave["number"])
    with pytest.raises(StateError, match="planned"):
        waves.add_order(wh, wave["number"], "ORD-2")


def test_release_reserves_drafts_and_adopts_confirmed(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 6)
    make_order(wh, "ORD-2", 6)
    orders.confirm_order(wh, "ORD-2")  # reserves LOT-EARLY x6
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    waves.add_order(wh, wave["number"], "ORD-2")
    released = waves.release_wave(wh, wave["number"])
    assert released["status"] == "released"
    assert member(released, "ORD-1")["status"] == "reserved"
    assert member(released, "ORD-2")["status"] == "reserved"
    assert orders.get_order(wh, "ORD-1")["status"] == "confirmed"
    outcomes = {o["order"]: o["outcome"] for o in released["release_outcomes"]}
    assert outcomes == {"ORD-1": "reserved", "ORD-2": "reserved"}


def test_release_failure_is_per_order_and_retryable(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-BIG", 25)  # only 20 exist
    make_order(wh, "ORD-OK", 5)
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-BIG")
    waves.add_order(wh, wave["number"], "ORD-OK")
    released = waves.release_wave(wh, wave["number"])
    assert member(released, "ORD-BIG")["status"] == "failed"
    assert member(released, "ORD-BIG")["failure_reason"]
    assert member(released, "ORD-OK")["status"] == "reserved"
    assert orders.get_order(wh, "ORD-BIG")["status"] == "draft"
    # No partial reservation leaked from the failed confirm.
    reserved = wh.execute("SELECT COALESCE(SUM(reserved_units),0) AS n FROM stock").fetchone()
    assert int(reserved["n"]) == 5
    # Shrink the order via cancel+recreate is not needed: retry after
    # removing the failed member leaves a clean wave.
    waves.remove_order(wh, wave["number"], "ORD-BIG", reason="short stock")
    retried = waves.release_wave(wh, wave["number"])
    assert retried["release_outcomes"][0]["outcome"] == "already_reserved"


def test_pick_list_merges_stops_in_walk_order(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 12)  # FEFO: 10 early (loc2) + 2 late (loc1)
    make_order(wh, "ORD-2", 3)  # 3 late (loc1)
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    waves.add_order(wh, wave["number"], "ORD-2")
    with pytest.raises(StateError, match="release"):
        waves.pick_list(wh, wave["number"])
    waves.release_wave(wh, wave["number"])
    listing = waves.pick_list(wh, wave["number"])
    assert listing["stop_count"] == 2
    assert listing["total_units"] == 15
    # Walk order is aisle/rack, not expiry: FZ-A01-1 first.
    assert [s["location_code"] for s in listing["stops"]] == ["FZ-A01-1", "FZ-A02-1"]
    first_stop_orders = {line["order_reference"] for line in listing["stops"][0]["lines"]}
    assert first_stop_orders == {"ORD-1", "ORD-2"}


def test_pick_through_wave_completes_it(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 4)
    make_order(wh, "ORD-2", 2)
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    waves.add_order(wh, wave["number"], "ORD-2")
    waves.release_wave(wh, wave["number"])
    listing = waves.pick_list(wh, wave["number"])
    lines = [line for stop in listing["stops"] for line in stop["lines"]]
    # Partial pick moves the wave into picking.
    partial = waves.pick(wh, wave["number"], allocation_id=lines[0]["allocation_id"], qty=1)
    assert partial["status"] == "picking"
    for line in lines:
        remaining = wh.execute(
            "SELECT qty_units, status FROM allocations WHERE id = ?",
            (line["allocation_id"],),
        ).fetchone()
        if remaining["status"] == "reserved":
            waves.pick(wh, wave["number"], allocation_id=line["allocation_id"])
    done = waves.get_wave(wh, wave["number"])
    assert done["status"] == "completed"
    assert done["completed_at"]
    assert all(m["status"] == "done" for m in done["orders"])
    assert orders.get_order(wh, "ORD-1")["qty_picked"] == 4


def test_pick_rejects_allocation_outside_wave(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 2)
    make_order(wh, "ORD-OUT", 2)
    orders.confirm_order(wh, "ORD-OUT")
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    waves.release_wave(wh, wave["number"])
    outside = wh.execute(
        "SELECT a.id FROM allocations a JOIN order_lines ol ON ol.id = a.order_line_id "
        "JOIN orders o ON o.id = ol.order_id WHERE o.reference = 'ORD-OUT'"
    ).fetchone()
    with pytest.raises(NotFoundError):
        waves.pick(wh, wave["number"], allocation_id=int(outside["id"]))


def test_short_pick_mirrors_order_behaviour(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 5)
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    waves.release_wave(wh, wave["number"])
    line = waves.pick_list(wh, wave["number"])["stops"][0]["lines"][0]
    result = waves.short_pick(
        wh,
        wave["number"],
        allocation_id=line["allocation_id"],
        picked_qty=3,
        reason="two cases crushed",
    )
    order = orders.get_order(wh, "ORD-1")
    assert order["qty_picked"] == 3
    assert order["lines"][0]["qty_short"] == 2
    # Short-closed at pack time completes the member and the wave.
    orders_fulfilment.pack_order(wh, "ORD-1", allow_short=True, note="crushed")
    synced = waves.complete_wave(wh, wave["number"])
    assert synced["status"] == "completed"
    assert result["status"] == "picking"


def test_complete_blocked_by_open_member(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 2)
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    waves.release_wave(wh, wave["number"])
    with pytest.raises(StateError, match="ORD-1"):
        waves.complete_wave(wh, wave["number"])


def test_cancel_wave_leaves_orders_and_reservations(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 4)
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    waves.release_wave(wh, wave["number"])
    cancelled = waves.cancel_wave(wh, wave["number"], reason="dock closed")
    assert cancelled["status"] == "cancelled"
    order = orders.get_order(wh, "ORD-1")
    assert order["status"] == "confirmed"
    assert order["lines"][0]["qty_reserved"] == 4
    # The order is free to join a fresh wave.
    fresh = waves.create_wave(wh)
    waves.add_order(wh, fresh["number"], "ORD-1")


def test_cancel_refused_after_picking_starts(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 4)
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    waves.release_wave(wh, wave["number"])
    line = waves.pick_list(wh, wave["number"])["stops"][0]["lines"][0]
    waves.pick(wh, wave["number"], allocation_id=line["allocation_id"], qty=1)
    with pytest.raises(StateError, match="picked"):
        waves.cancel_wave(wh, wave["number"])


def test_release_raises_labour_task_when_labour_exists(wh: sqlite3.Connection) -> None:
    apply_labour_schema(wh)
    make_order(wh, "ORD-1", 12)  # two location stops
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    released = waves.release_wave(wh, wave["number"])
    assert released["labour_task_number"].startswith("TASK-")
    task = wh.execute(
        "SELECT kind, reference_code, planned_minutes, status FROM labour_tasks"
    ).fetchone()
    assert task["kind"] == "pick"
    assert task["reference_code"] == wave["number"]
    assert int(task["planned_minutes"]) == 15  # floor beats 2 stops x 5
    assert task["status"] == "open"
    # Re-release does not raise a second task.
    waves.release_wave(wh, wave["number"])
    count = wh.execute("SELECT COUNT(*) AS n FROM labour_tasks").fetchone()
    assert int(count["n"]) == 1


def test_release_without_labour_tables_still_works(wh: sqlite3.Connection) -> None:
    # Simulate a pre-labour database: release must not depend on it.
    wh.execute("DROP TABLE IF EXISTS labour_tasks")
    wh.execute("DROP TABLE IF EXISTS labour_shifts")
    wh.execute("DROP TABLE IF EXISTS labour_workers")
    wh.commit()
    make_order(wh, "ORD-1", 2)
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    released = waves.release_wave(wh, wave["number"])
    assert released["labour_task_number"] == ""


def test_reports_progress_locations_aging(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 12)
    make_order(wh, "ORD-2", 3)
    wave = waves.create_wave(wh, zone="freezer")
    waves.add_order(wh, wave["number"], "ORD-1")
    waves.add_order(wh, wave["number"], "ORD-2")
    waves.release_wave(wh, wave["number"])

    progress = waves_reports.wave_progress(wh)
    assert progress["open_waves"] == 1
    entry = progress["waves"][0]
    assert entry["orders"] == 2
    assert entry["qty_ordered"] == 15
    assert entry["qty_reserved"] == 15

    locations = waves_reports.location_picks(wh, wave["number"])
    assert locations["location_count"] == 2
    assert locations["reserved_units"] == 15
    assert locations["locations"][0]["location_code"] == "FZ-A01-1"

    aging = waves_reports.order_aging(wh, as_of="2027-01-05T08:00:00Z")
    assert sum(aging["buckets"].values()) == 2
    assert all(o["age_days"] >= 0 for o in aging["orders"])


def test_audit_trail_records_wave_lifecycle(wh: sqlite3.Connection) -> None:
    make_order(wh, "ORD-1", 2)
    wave = waves.create_wave(wh)
    waves.add_order(wh, wave["number"], "ORD-1")
    waves.release_wave(wh, wave["number"], actor="ops-lead")
    actions = [
        str(row["action"])
        for row in wh.execute("SELECT action FROM audit_log WHERE entity = 'wave' ORDER BY id")
    ]
    assert actions == ["wave.create", "wave.add_order", "wave.release", "wave.order_reserved"]
