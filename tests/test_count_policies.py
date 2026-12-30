"""Cycle-count policies: ABC classes, schedule, tasks, analytics."""

from __future__ import annotations

import sqlite3

import pytest

from counts_helpers import add_lot, add_stock, seed_warehouse
from frostline import count_policies, count_policies_reports, counts
from frostline.count_policies_schema import apply_count_policies_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)

AS_OF = "2026-12-26"


@pytest.fixture(autouse=True)
def _policies_schema(conn: sqlite3.Connection) -> None:
    apply_count_policies_schema(conn)


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    """A-01-1 fast (A), A-01-2 medium (B), Q-01/C-01-1 quiet (C).

    Velocity in the 90-day window to 2026-12-26: A-01-1 receives
    600, A-01-2 picks 150, C-01-1 receives 10, Q-01 nothing. A
    ``count`` adjustment of 900 at Q-01 must not promote it.
    """
    seed_warehouse(conn)
    add_lot(conn, lot_id=1, product_id=1, lot_code="LOT-9")
    add_lot(conn, lot_id=2, product_id=3, lot_code="LOT-3")
    add_lot(conn, lot_id=3, product_id=2, lot_code="LOT-7")
    add_stock(conn, lot_id=1, location_id=1, qty=40)
    add_stock(conn, lot_id=2, location_id=1, qty=25)
    add_stock(conn, lot_id=3, location_id=4, qty=10)
    movements = [
        ("receive", 1, None, 1, 600, "2026-12-01T08:00:00Z"),
        ("pick", 1, 2, None, -150, "2026-12-02T08:00:00Z"),
        ("receive", 3, None, 4, 10, "2026-12-03T08:00:00Z"),
        ("count", 1, 3, 3, 900, "2026-12-04T08:00:00Z"),
        ("receive", 2, None, 1, 50, "2026-08-01T08:00:00Z"),  # outside window
    ]
    for kind, lot_id, from_id, to_id, qty, at in movements:
        conn.execute(
            "INSERT INTO movements (kind, lot_id, from_location_id, "
            "to_location_id, qty_units, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (kind, lot_id, from_id, to_id, qty, at),
        )
    conn.commit()
    return conn


def make_policy(conn: sqlite3.Connection, code: str = "STD", **overrides: object) -> dict:
    terms: dict[str, object] = {
        "code": code,
        "name": "Standard programme",
        "window_days": 90,
        "a_min_velocity_units": 500,
        "b_min_velocity_units": 100,
        "a_frequency_days": 30,
        "b_frequency_days": 90,
        "c_frequency_days": 180,
        "tolerance_bps": 200,
        "count_minutes": 45,
    }
    terms.update(overrides)
    return count_policies.create_policy(conn, **terms)  # type: ignore[arg-type]


def active_policy(conn: sqlite3.Connection, code: str = "STD") -> dict:
    make_policy(conn, code)
    return count_policies.activate_policy(conn, code)


def add_completed_count(
    conn: sqlite3.Connection,
    *,
    location_id: int,
    completed_at: str,
    lines: list[tuple[int, int, int]] | None = None,
) -> int:
    cursor = conn.execute(
        "INSERT INTO counts (location_id, status, started_at, completed_at, "
        "counted_by) VALUES (?, 'completed', ?, ?, 'sam')",
        (location_id, completed_at, completed_at),
    )
    count_id = int(cursor.lastrowid or 0)
    for lot_id, expected, counted in lines or []:
        conn.execute(
            "INSERT INTO count_lines (count_id, lot_id, expected_qty, counted_qty) "
            "VALUES (?, ?, ?, ?)",
            (count_id, lot_id, expected, counted),
        )
    conn.commit()
    return count_id


# ------------------------------------------------------------------ policy


def test_create_amend_activate_retire(warehouse: sqlite3.Connection) -> None:
    policy = make_policy(warehouse)
    assert policy["status"] == "draft"
    assert policy["code"] == "STD"
    amended = count_policies.amend_policy(warehouse, "std", a_frequency_days=14)
    assert amended["a_frequency_days"] == 14
    active = count_policies.activate_policy(warehouse, "STD", actor="sam")
    assert active["status"] == "active"
    assert active["activated_at"]
    with pytest.raises(StateError, match="only a draft"):
        count_policies.amend_policy(warehouse, "STD", a_frequency_days=7)
    retired = count_policies.retire_policy(warehouse, "STD")
    assert retired["status"] == "retired"
    assert retired["cancelled_items"] == 0
    with pytest.raises(StateError, match="already retired"):
        count_policies.retire_policy(warehouse, "STD")
    audit = warehouse.execute(
        "SELECT action FROM audit_log WHERE entity = 'count_policy' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "count_policy.create",
        "count_policy.amend",
        "count_policy.activate",
        "count_policy.retire",
    ]


def test_policy_validation_and_conflicts(warehouse: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="greater than b_min"):
        make_policy(warehouse, a_min_velocity_units=100, b_min_velocity_units=100)
    with pytest.raises(ValidationError, match="a <= b <= c"):
        make_policy(warehouse, a_frequency_days=120)
    with pytest.raises(ValidationError, match="tolerance_bps"):
        make_policy(warehouse, tolerance_bps=10001)
    with pytest.raises(ValidationError, match="whole number"):
        make_policy(warehouse, window_days=True)
    make_policy(warehouse)
    with pytest.raises(ConflictError, match="already exists"):
        make_policy(warehouse)
    with pytest.raises(NotFoundError):
        count_policies.get_policy(warehouse, "NOPE")
    count_policies.activate_policy(warehouse, "STD")
    make_policy(warehouse, "ALT")
    with pytest.raises(ConflictError, match="already active"):
        count_policies.activate_policy(warehouse, "ALT")


def test_services_require_schema(warehouse: sqlite3.Connection) -> None:
    warehouse.execute("DROP TABLE count_schedule_items")
    warehouse.execute("DROP TABLE count_policies")
    with pytest.raises(DatabaseError, match="count policy tables are missing"):
        make_policy(warehouse)
    with pytest.raises(DatabaseError):
        count_policies.due_locations(warehouse, as_of=AS_OF)


def test_no_active_policy_is_typed(warehouse: sqlite3.Connection) -> None:
    make_policy(warehouse)
    with pytest.raises(StateError, match="no count policy is active"):
        count_policies.due_locations(warehouse, as_of=AS_OF)
    # A named draft can still be previewed before activation.
    assert count_policies.due_locations(warehouse, policy_code="STD", as_of=AS_OF)


# ------------------------------------------------------------ classification


def test_classify_locations_by_velocity(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    report = count_policies.classify_locations(warehouse, as_of=AS_OF)
    by_code = {item["location_code"]: item for item in report["locations"]}
    assert by_code["A-01-1"]["abc_class"] == "A"
    assert by_code["A-01-1"]["velocity_units"] == 600
    assert by_code["A-01-2"]["abc_class"] == "B"
    assert by_code["A-01-2"]["velocity_units"] == 150
    assert by_code["C-01-1"]["abc_class"] == "C"
    # The 900-unit count adjustment does not promote Q-01.
    assert by_code["Q-01"]["abc_class"] == "C"
    assert by_code["Q-01"]["velocity_units"] == 0
    assert "OLD-01" not in by_code  # decommissioned locations excluded
    assert report["summary"] == {
        "locations_classified": 4,
        "a_class": 1,
        "b_class": 1,
        "c_class": 2,
        "due": 4,
        "never_counted": 4,
    }


def test_classify_products_by_velocity(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    report = count_policies.classify_products(warehouse, as_of=AS_OF)
    by_sku = {(item["customer_code"], item["sku"]): item for item in report["products"]}
    # ACME PEAS: 600 received + 150 picked in window; count excluded.
    assert by_sku[("ACME", "PEAS")]["velocity_units"] == 750
    assert by_sku[("ACME", "PEAS")]["abc_class"] == "A"
    assert by_sku[("BETA", "PEAS")]["abc_class"] == "C"
    # CORN only moved outside the window but is stocked, so classed C.
    assert by_sku[("ACME", "CORN")]["velocity_units"] == 0
    assert by_sku[("ACME", "CORN")]["abc_class"] == "C"


def test_due_locations_frequency_and_horizon(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    # A location counted 2026-11-01, 30-day frequency: due 2026-12-01.
    add_completed_count(warehouse, location_id=1, completed_at="2026-11-01T09:00:00Z")
    # B location counted recently: due 2027-03-20, not due.
    add_completed_count(warehouse, location_id=2, completed_at="2026-12-20T09:00:00Z")
    due = count_policies.due_locations(warehouse, as_of=AS_OF)
    codes = [item["location_code"] for item in due]
    assert codes[0] in ("Q-01", "C-01-1")  # never counted lead
    assert "A-01-2" not in codes
    fast = next(item for item in due if item["location_code"] == "A-01-1")
    assert fast["due_date"] == "2026-12-01"
    assert fast["days_overdue"] == 25
    assert fast["never_counted"] is False
    # Horizon reaches the B location only once it covers 2027-03-20.
    wide = count_policies.due_locations(warehouse, as_of=AS_OF, horizon_days=90)
    assert "A-01-2" in [item["location_code"] for item in wide]


# ----------------------------------------------------------------- schedule


def test_generate_schedule_idempotent_and_skips(
    warehouse: sqlite3.Connection,
) -> None:
    active_policy(warehouse)
    add_completed_count(warehouse, location_id=1, completed_at="2026-11-01T09:00:00Z")
    add_completed_count(warehouse, location_id=2, completed_at="2026-12-20T09:00:00Z")
    counts.start_count(warehouse, location_code="Q-01")
    result = count_policies.generate_schedule(warehouse, as_of=AS_OF, actor="sam")
    created = {item["location_code"] for item in result["created"]}
    assert created == {"A-01-1", "C-01-1"}
    assert result["skipped"] == [
        {
            "location_code": "Q-01",
            "reason": "open_count",
            "open_count_id": result["skipped"][0]["open_count_id"],
        }
    ]
    again = count_policies.generate_schedule(warehouse, as_of=AS_OF)
    assert again["created"] == []
    reasons = {item["location_code"]: item["reason"] for item in again["skipped"]}
    assert reasons == {
        "A-01-1": "already_scheduled",
        "C-01-1": "already_scheduled",
        "Q-01": "open_count",
    }
    schedule = count_policies.list_schedule(warehouse, status="scheduled")
    assert {item["location_code"] for item in schedule} == {"A-01-1", "C-01-1"}


def test_generate_closes_satisfied_items(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    result = count_policies.generate_schedule(warehouse, as_of=AS_OF)
    assert len(result["created"]) == 4
    started = counts.start_count(warehouse, location_code="A-01-1")
    counts.record_count_line(
        warehouse, started["id"], lot_reference="ACME:PEAS:LOT-9", counted_qty=40
    )
    counts.record_count_line(
        warehouse, started["id"], lot_reference="ACME:CORN:LOT-3", counted_qty=25
    )
    counts.complete_count(warehouse, started["id"])
    again = count_policies.generate_schedule(warehouse, as_of=AS_OF)
    assert again["closed_items"] == 1
    completed = count_policies.list_schedule(warehouse, status="completed")
    assert len(completed) == 1
    assert completed[0]["location_code"] == "A-01-1"
    assert completed[0]["count_id"] == started["id"]


def test_generate_requires_active_policy(warehouse: sqlite3.Connection) -> None:
    make_policy(warehouse)
    with pytest.raises(StateError, match="not active"):
        count_policies.generate_schedule(warehouse, policy_code="STD", as_of=AS_OF)


def test_cancel_schedule_item(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    result = count_policies.generate_schedule(warehouse, as_of=AS_OF)
    item_id = result["created"][0]["schedule_item_id"]
    cancelled = count_policies.cancel_schedule_item(warehouse, item_id)
    assert cancelled["status"] == "cancelled"
    with pytest.raises(StateError, match="cannot be cancelled"):
        count_policies.cancel_schedule_item(warehouse, item_id)
    with pytest.raises(NotFoundError):
        count_policies.cancel_schedule_item(warehouse, 9999)


def test_retire_cancels_open_items(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    count_policies.generate_schedule(warehouse, as_of=AS_OF)
    retired = count_policies.retire_policy(warehouse, "STD")
    assert retired["cancelled_items"] == 4
    assert count_policies.list_schedule(warehouse, status="scheduled") == []


# -------------------------------------------------------------------- tasks


def test_create_count_tasks_links_labour(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    add_completed_count(warehouse, location_id=1, completed_at="2026-11-01T09:00:00Z")
    count_policies.generate_schedule(warehouse, as_of=AS_OF)
    result = count_policies.create_count_tasks(warehouse, as_of=AS_OF, actor="sam")
    assert result["labour_available"] is True
    assert result["summary"]["tasks_created"] == 4
    fast = next(task for task in result["tasks"] if task["location_code"] == "A-01-1")
    assert fast["priority"] == "urgent"  # A-class and overdue
    assert fast["planned_minutes"] == 45
    row = warehouse.execute(
        "SELECT * FROM labour_tasks WHERE id = ?", (fast["task_id"],)
    ).fetchone()
    assert row["kind"] == "count"
    assert row["reference_kind"] == "count"
    assert row["reference_code"] == "A-01-1"
    assert row["status"] == "open"
    items = count_policies.list_schedule(warehouse, status="task_created")
    assert len(items) == 4
    assert all(item["labour_task_id"] for item in items)
    again = count_policies.create_count_tasks(warehouse, as_of=AS_OF)
    assert again["summary"]["tasks_created"] == 0


def test_create_count_tasks_without_labour(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    count_policies.generate_schedule(warehouse, as_of=AS_OF)
    warehouse.execute("DROP TABLE labour_tasks")
    warehouse.commit()
    result = count_policies.create_count_tasks(warehouse, as_of=AS_OF)
    assert result["labour_available"] is False
    assert result["summary"]["tasks_created"] == 0
    assert len(count_policies.list_schedule(warehouse, status="scheduled")) == 4


# ------------------------------------------------------------------ reports


def test_variance_analytics(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    # A location: one line at tolerance edge, one shrinkage line.
    add_completed_count(
        warehouse,
        location_id=1,
        completed_at="2026-12-10T09:00:00Z",
        lines=[(1, 100, 98), (2, 50, 40)],
    )
    # C location in the chiller: found stock and an exact line.
    add_completed_count(
        warehouse,
        location_id=4,
        completed_at="2026-12-12T09:00:00Z",
        lines=[(3, 0, 5), (1, 20, 20)],
    )
    # Outside the period: ignored.
    add_completed_count(
        warehouse,
        location_id=1,
        completed_at="2026-10-01T09:00:00Z",
        lines=[(1, 10, 0)],
    )
    report = count_policies_reports.variance_analytics(
        warehouse, period_start="2026-12-01", period_end=AS_OF
    )
    overall = report["overall"]
    assert overall["counts_completed"] == 2
    assert overall["lines_counted"] == 4
    assert overall["exact_lines"] == 1
    assert overall["accuracy_bp"] == 2500
    assert overall["within_tolerance_lines"] == 2
    assert overall["within_tolerance_bp"] == 5000
    assert overall["shrinkage_units"] == 12
    assert overall["overage_units"] == 5
    assert overall["net_variance_units"] == -7
    assert overall["gross_variance_units"] == 17
    by_class = {item["abc_class"]: item for item in report["by_class"]}
    assert by_class["A"]["shrinkage_units"] == 12
    assert by_class["A"]["within_tolerance_lines"] == 1
    assert by_class["B"]["lines_counted"] == 0
    assert by_class["B"]["accuracy_bp"] is None
    assert by_class["C"]["overage_units"] == 5
    by_chamber = {item["chamber_code"]: item for item in report["by_chamber"]}
    assert by_chamber["FZ-01"]["lines_counted"] == 2
    assert by_chamber["CH-01"]["lines_counted"] == 2
    assert [item["month"] for item in report["shrinkage_trend"]] == ["2026-12"]
    with pytest.raises(ValidationError, match="before period start"):
        count_policies_reports.variance_analytics(
            warehouse, period_start=AS_OF, period_end="2026-12-01"
        )


def test_compliance_report(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    add_completed_count(warehouse, location_id=1, completed_at="2026-11-01T09:00:00Z")
    add_completed_count(warehouse, location_id=2, completed_at="2026-12-20T09:00:00Z")
    count_policies.generate_schedule(warehouse, as_of=AS_OF)
    report = count_policies_reports.compliance_report(warehouse, as_of=AS_OF)
    assert report["locations"] == 4
    assert report["due"] == 3
    assert report["overdue"] == 1
    assert report["never_counted"] == 2
    assert report["compliance_bp"] == 2500
    assert report["scheduled_items"] == 3
    by_class = {item["abc_class"]: item for item in report["by_class"]}
    assert by_class["A"] == {"abc_class": "A", "locations": 1, "due": 1, "overdue": 1}
    assert by_class["B"]["due"] == 0
    assert by_class["C"]["due"] == 2
    assert report["due_locations"][0]["never_counted"] is True
