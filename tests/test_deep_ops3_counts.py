"""Deep boundary tests for ABC cycle-count policies.

Thresholds at equality, velocity-window first/last instants, due
dates landing exactly on ``as_of`` or on the horizon, and floored
basis points in variance and compliance reporting.
"""

from __future__ import annotations

import random
import sqlite3

import pytest

from counts_helpers import add_lot, seed_warehouse
from frostline import (
    count_policies,
    count_policies_reports,
)
from frostline.count_policies_schema import apply_count_policies_schema
from frostline.errors import ValidationError

AS_OF = "2026-12-26"
JAN = {"period_start": "2026-01-01", "period_end": "2026-01-31"}


# ------------------------------------------------------------- count setup


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_count_policies_schema(conn)
    seed_warehouse(conn)
    add_lot(conn, lot_id=1, product_id=1, lot_code="LOT-9")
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


def active_policy(conn: sqlite3.Connection, code: str = "STD", **overrides: object) -> dict:
    make_policy(conn, code, **overrides)
    return count_policies.activate_policy(conn, code)


def move(
    conn: sqlite3.Connection,
    *,
    qty: int,
    at: str,
    kind: str = "receive",
    from_id: int | None = None,
    to_id: int | None = 1,
    lot_id: int = 1,
) -> None:
    conn.execute(
        "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
        "qty_units, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (kind, lot_id, from_id, to_id, qty, at),
    )
    conn.commit()


def completed_count(
    conn: sqlite3.Connection,
    *,
    location_id: int,
    completed_at: str,
    lines: list[tuple[int, int]] | None = None,
) -> None:
    cursor = conn.execute(
        "INSERT INTO counts (location_id, status, started_at, completed_at, "
        "counted_by) VALUES (?, 'completed', ?, ?, 'sam')",
        (location_id, completed_at, completed_at),
    )
    for expected, counted in lines or []:
        # count_lines is unique per lot, so each line gets its own lot.
        next_lot = int(
            conn.execute("SELECT COALESCE(MAX(id), 0) + 1 AS n FROM lots").fetchone()["n"]
        )
        add_lot(conn, lot_id=next_lot, product_id=1, lot_code=f"VAR-{next_lot}")
        conn.execute(
            "INSERT INTO count_lines (count_id, lot_id, expected_qty, counted_qty) "
            "VALUES (?, ?, ?, ?)",
            (int(cursor.lastrowid or 0), next_lot, expected, counted),
        )
    conn.commit()


def location_class(conn: sqlite3.Connection, code: str = "A-01-1", as_of: str = AS_OF) -> dict:
    report = count_policies.classify_locations(conn, as_of=as_of)
    return next(item for item in report["locations"] if item["location_code"] == code)


# ------------------------------------------------------- ABC threshold edges


@pytest.mark.parametrize(
    ("velocity", "expected"),
    [(501, "A"), (500, "A"), (499, "B"), (101, "B"), (100, "B"), (99, "C"), (1, "C")],
)
def test_abc_threshold_equality(
    warehouse: sqlite3.Connection, velocity: int, expected: str
) -> None:
    active_policy(warehouse)
    move(warehouse, qty=velocity, at="2026-12-01T08:00:00Z")
    item = location_class(warehouse)
    assert item["velocity_units"] == velocity
    assert item["abc_class"] == expected


def test_zero_b_threshold_classes_quiet_locations_b(warehouse: sqlite3.Connection) -> None:
    # b_min = 0 is accepted, and "at or above B" then captures velocity 0.
    active_policy(warehouse, b_min_velocity_units=0)
    assert location_class(warehouse, "Q-01")["abc_class"] == "B"
    assert location_class(warehouse, "Q-01")["frequency_days"] == 90


def test_velocity_window_first_and_last_instants(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)  # 90 days to 2026-12-26 starts 2026-09-28
    move(warehouse, qty=10, at="2026-09-27T23:59:59Z")  # day before window
    move(warehouse, qty=20, at="2026-09-28T00:00:00Z")  # first instant
    move(warehouse, qty=40, at="2026-12-26T23:59:59Z")  # last instant
    move(warehouse, qty=80, at="2026-12-27T00:00:00Z")  # after as_of
    assert location_class(warehouse)["velocity_units"] == 60
    report = count_policies.classify_locations(warehouse, as_of=AS_OF)
    assert (report["window_start"], report["window_end"]) == ("2026-09-28", AS_OF)


def test_one_day_window_counts_only_as_of(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse, window_days=1)
    move(warehouse, qty=10, at="2026-12-25T23:59:59Z")
    move(warehouse, qty=20, at="2026-12-26T00:00:00Z")
    assert location_class(warehouse)["velocity_units"] == 20


def test_velocity_sums_both_sides_and_ignores_count_kind(
    warehouse: sqlite3.Connection,
) -> None:
    active_policy(warehouse)
    move(warehouse, qty=300, at="2026-12-01T08:00:00Z", to_id=1)
    move(warehouse, qty=-200, at="2026-12-02T08:00:00Z", kind="pick", from_id=1, to_id=None)
    # In-place damage touches the location once, not twice.
    move(warehouse, qty=-50, at="2026-12-03T08:00:00Z", kind="damage", from_id=1, to_id=1)
    move(warehouse, qty=999, at="2026-12-04T08:00:00Z", kind="count", from_id=1, to_id=1)
    assert location_class(warehouse)["velocity_units"] == 550


def test_seeded_velocity_matches_independent_model(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    rng = random.Random(20261226)
    kinds = ["receive", "pick", "damage", "count", "move"]
    model = {1: 0, 2: 0, 3: 0, 4: 0}
    for _ in range(120):
        kind = rng.choice(kinds)
        from_id = rng.choice([None, 1, 2, 3, 4])
        to_id = rng.choice([None, 1, 2, 3, 4])
        qty = rng.randint(-300, 300)
        day = rng.randint(1, 28)
        month = rng.choice([8, 9, 10, 11, 12])
        at = f"2026-{month:02d}-{day:02d}T08:00:00Z"
        move(warehouse, qty=qty, at=at, kind=kind, from_id=from_id, to_id=to_id)
        if kind != "count" and "2026-09-28" <= at[:10] <= AS_OF:
            for location_id in {from_id, to_id} - {None}:
                model[int(location_id)] += abs(qty)  # type: ignore[arg-type]
    report = count_policies.classify_locations(warehouse, as_of=AS_OF)
    by_id = {item["location_id"]: item["velocity_units"] for item in report["locations"]}
    assert by_id == model


# ------------------------------------------------------------ due-date edges


def test_due_exactly_on_as_of_is_due_not_overdue(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    move(warehouse, qty=600, at="2026-12-01T08:00:00Z")  # A, 30-day frequency
    completed_count(warehouse, location_id=1, completed_at="2026-11-26T09:00:00Z")
    item = location_class(warehouse)
    assert item["due_date"] == AS_OF
    assert item["is_due"] is True
    assert item["days_overdue"] == 0
    report = count_policies_reports.compliance_report(warehouse, as_of=AS_OF)
    by_class = {row["abc_class"]: row for row in report["by_class"]}
    assert by_class["A"]["due"] == 1
    assert by_class["A"]["overdue"] == 0


def test_due_tomorrow_is_not_due(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    move(warehouse, qty=600, at="2026-12-01T08:00:00Z")
    completed_count(warehouse, location_id=1, completed_at="2026-11-27T09:00:00Z")
    item = location_class(warehouse)
    assert item["due_date"] == "2026-12-27"
    assert item["is_due"] is False
    assert item["days_overdue"] == -1
    codes = [row["location_code"] for row in count_policies.due_locations(warehouse, as_of=AS_OF)]
    assert "A-01-1" not in codes
    codes = [
        row["location_code"]
        for row in count_policies.due_locations(warehouse, as_of=AS_OF, horizon_days=1)
    ]
    assert "A-01-1" in codes


def test_horizon_equality_includes_due_date(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    move(warehouse, qty=150, at="2026-12-01T08:00:00Z", to_id=2)  # B, 90 days
    completed_count(warehouse, location_id=2, completed_at="2026-12-20T09:00:00Z")
    # Due 2027-03-20, exactly 84 days after 2026-12-26.
    short = count_policies.due_locations(warehouse, as_of=AS_OF, horizon_days=83)
    exact = count_policies.due_locations(warehouse, as_of=AS_OF, horizon_days=84)
    assert "A-01-2" not in [row["location_code"] for row in short]
    assert "A-01-2" in [row["location_code"] for row in exact]
    created = count_policies.generate_schedule(warehouse, as_of=AS_OF, horizon_days=84)
    assert "A-01-2" in {row["location_code"] for row in created["created"]}


def test_due_date_crosses_leap_february(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    move(warehouse, qty=600, at="2024-02-01T08:00:00Z")
    completed_count(warehouse, location_id=1, completed_at="2024-02-10T09:00:00Z")
    item = location_class(warehouse, as_of="2024-03-11")
    assert item["due_date"] == "2024-03-11"  # 2024 is a leap year
    assert item["days_overdue"] == 0


def test_horizon_bounds_are_typed(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    with pytest.raises(ValidationError):
        count_policies.due_locations(warehouse, as_of=AS_OF, horizon_days=-1)
    with pytest.raises(ValidationError):
        count_policies.due_locations(warehouse, as_of=AS_OF, horizon_days=3651)


# --------------------------------------------------------- variance bp edges


def variance(conn: sqlite3.Connection, lines: list[tuple[int, int]], **policy: object) -> dict:
    existing = conn.execute("SELECT COUNT(*) AS n FROM count_policies").fetchone()["n"]
    code = "VAR" if not existing else f"VAR{existing + 1}"
    make_policy(conn, code, **policy)
    completed_count(conn, location_id=1, completed_at="2026-12-10T09:00:00Z", lines=lines)
    report = count_policies_reports.variance_analytics(
        conn, period_start="2026-12-01", period_end=AS_OF, policy_code=code
    )
    return report["overall"]


@pytest.mark.parametrize(
    ("lines", "accuracy_bp"),
    [
        ([(10, 10), (10, 9), (10, 11)], 3333),  # 1/3 floored, not 3334
        ([(10, 10), (10, 10), (10, 9)], 6666),  # 2/3 floored
        ([(10, 10)], 10000),
        ([(10, 9)], 0),
    ],
)
def test_accuracy_bp_is_floored(
    warehouse: sqlite3.Connection, lines: list[tuple[int, int]], accuracy_bp: int
) -> None:
    assert variance(warehouse, lines)["accuracy_bp"] == accuracy_bp


def test_shrinkage_bp_of_expected_is_floored(warehouse: sqlite3.Connection) -> None:
    overall = variance(warehouse, [(3, 2)])  # shrinkage 1 of expected 3
    assert overall["shrinkage_bp_of_expected"] == 3333
    assert overall["within_tolerance_bp"] == 0


def test_tolerance_equality_and_one_unit_beyond(warehouse: sqlite3.Connection) -> None:
    # 200 bps of 1000 is exactly 20; of 50 is exactly 1.
    overall = variance(warehouse, [(1000, 980), (1000, 979), (50, 49), (50, 48)])
    assert overall["within_tolerance_lines"] == 2
    assert overall["within_tolerance_bp"] == 5000


def test_zero_expected_tolerance(warehouse: sqlite3.Connection) -> None:
    overall = variance(warehouse, [(0, 0), (0, 1)])
    assert overall["within_tolerance_lines"] == 1
    assert overall["exact_lines"] == 1
    assert overall["shrinkage_bp_of_expected"] is None  # no expected units


def test_zero_and_full_tolerance(warehouse: sqlite3.Connection) -> None:
    overall = variance(warehouse, [(100, 100), (100, 99)], tolerance_bps=0)
    assert overall["within_tolerance_lines"] == 1
    warehouse.execute("DELETE FROM count_lines")
    warehouse.execute("DELETE FROM counts")
    warehouse.commit()
    overall = variance(warehouse, [(100, 0), (100, 200), (100, 201)], tolerance_bps=10000)
    assert overall["within_tolerance_lines"] == 2  # variance == expected passes


def test_variance_period_edges_inclusive(warehouse: sqlite3.Connection) -> None:
    make_policy(warehouse, "VAR")
    for day in ("2026-11-30", "2026-12-01", "2026-12-26", "2026-12-27"):
        completed_count(warehouse, location_id=1, completed_at=f"{day}T09:00:00Z", lines=[(10, 10)])
    report = count_policies_reports.variance_analytics(
        warehouse, period_start="2026-12-01", period_end=AS_OF, policy_code="VAR"
    )
    assert report["overall"]["counts_completed"] == 2
    single = count_policies_reports.variance_analytics(
        warehouse, period_start=AS_OF, period_end=AS_OF, policy_code="VAR"
    )
    assert single["overall"]["counts_completed"] == 1


def test_variance_period_span_cap(warehouse: sqlite3.Connection) -> None:
    make_policy(warehouse, "VAR")
    ok = count_policies_reports.variance_analytics(
        warehouse, period_start="2026-01-01", period_end="2035-12-30", policy_code="VAR"
    )
    assert ok["overall"]["accuracy_bp"] is None  # nothing counted, not zero
    with pytest.raises(ValidationError, match="more than 3650"):
        count_policies_reports.variance_analytics(
            warehouse, period_start="2026-01-01", period_end="2035-12-31", policy_code="VAR"
        )


# ------------------------------------------------------------ compliance bp


def test_compliance_bp_floored_and_extremes(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    warehouse.execute("UPDATE locations SET status = 'decommissioned' WHERE id = 3")
    warehouse.commit()
    completed_count(warehouse, location_id=1, completed_at="2026-12-20T09:00:00Z")
    report = count_policies_reports.compliance_report(warehouse, as_of=AS_OF)
    assert report["locations"] == 3
    assert report["compliance_bp"] == 3333  # 1 of 3 on schedule, floored
    for location_id in (2, 4):
        completed_count(warehouse, location_id=location_id, completed_at="2026-12-20T09:00:00Z")
    report = count_policies_reports.compliance_report(warehouse, as_of=AS_OF)
    assert report["compliance_bp"] == 10000
    assert report["due"] == 0


def test_compliance_with_no_active_locations(warehouse: sqlite3.Connection) -> None:
    active_policy(warehouse)
    warehouse.execute("UPDATE locations SET status = 'decommissioned'")
    warehouse.commit()
    report = count_policies_reports.compliance_report(warehouse, as_of=AS_OF)
    assert report["locations"] == 0
    assert report["compliance_bp"] is None
    assert report["due_locations"] == []
