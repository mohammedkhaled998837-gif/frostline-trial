"""Service tests for workers, shifts, tasks, and labour reports."""

from __future__ import annotations

import inspect
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import labour, labour_reports, labour_tasks
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.labour_schema import apply_labour_schema


@pytest.fixture()
def lconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_labour_schema(conn)
    yield conn


def make_worker(conn: sqlite3.Connection, code: str = "W-01", **kwargs: object) -> dict:
    defaults: dict[str, object] = {
        "name": "Sam Picker",
        "role": "picker",
        "hourly_rate_cents": 1850,
    }
    defaults.update(kwargs)
    return labour.create_worker(conn, code=code, **defaults)  # type: ignore[arg-type]


def make_shift(conn: sqlite3.Connection, code: str = "W-01", **kwargs: object) -> dict:
    # This site's labour policy, stated explicitly as the service
    # requires: a 480-minute standard day, overtime at time-and-a-half.
    defaults: dict[str, object] = {
        "starts_at": "2026-12-26T06:00:00Z",
        "ends_at": "2026-12-26T16:00:00Z",
        "break_minutes": 30,
        "standard_minutes": 480,
        "overtime_multiplier_bps": 15000,
    }
    defaults.update(kwargs)
    return labour.create_shift(conn, code, **defaults)  # type: ignore[arg-type]


def make_task(conn: sqlite3.Connection, **kwargs: object) -> dict:
    defaults: dict[str, object] = {
        "kind": "pick",
        "title": "Pick order ORD-1001",
        "planned_minutes": 45,
    }
    defaults.update(kwargs)
    return labour_tasks.create_task(conn, **defaults)  # type: ignore[arg-type]


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    # Simulate a pre-migration database: once the builder wires the
    # migration the tables exist, so drop them to exercise the guard.
    apply_labour_schema(conn)
    conn.execute("DROP TABLE labour_tasks")
    conn.execute("DROP TABLE labour_shifts")
    conn.execute("DROP TABLE labour_workers")
    conn.commit()
    with pytest.raises(DatabaseError):
        labour.list_workers(conn)
    apply_labour_schema(conn)
    apply_labour_schema(conn)  # idempotent
    assert labour.list_workers(conn) == []
    conn.execute("DROP TABLE labour_tasks")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_labour_schema(conn)


def test_worker_create_duplicate_and_validation(lconn: sqlite3.Connection) -> None:
    worker = make_worker(lconn)
    assert worker["code"] == "W-01"
    assert worker["hourly_rate"] == "USD 18.50"
    assert worker["status"] == "active"
    with pytest.raises(ConflictError):
        make_worker(lconn)
    with pytest.raises(NotFoundError):
        labour.get_worker(lconn, "W-99")
    with pytest.raises(ValidationError):
        make_worker(lconn, "W-02", hourly_rate_cents=-1)
    with pytest.raises(ValidationError):
        make_worker(lconn, "W-02", hourly_rate_cents=True)
    with pytest.raises(ValidationError):
        make_worker(lconn, "not a code!")


def test_worker_update_and_status_lifecycle(lconn: sqlite3.Connection) -> None:
    make_worker(lconn)
    updated = labour.update_worker(lconn, "w-01", hourly_rate_cents=1925, role="lead")
    assert updated["hourly_rate_cents"] == 1925
    assert updated["role"] == "lead"
    with pytest.raises(ValidationError):
        labour.update_worker(lconn, "W-01")
    suspended = labour.set_worker_status(lconn, "W-01", "suspended")
    assert suspended["status"] == "suspended"
    assert suspended["status_changed_at"]
    with pytest.raises(StateError):
        make_shift(lconn)
    labour.set_worker_status(lconn, "W-01", "active")
    labour.set_worker_status(lconn, "W-01", "left")
    with pytest.raises(StateError, match="cannot be reactivated"):
        labour.set_worker_status(lconn, "W-01", "active")
    assert [w["code"] for w in labour.list_workers(lconn, status="left")] == ["W-01"]


def test_shift_pay_overtime_and_single_rounding(lconn: sqlite3.Connection) -> None:
    make_worker(lconn)
    shift = make_shift(lconn)
    # 600 minutes less 30 break = 570 paid: 480 standard + 90 at 1.5x.
    # 1850 * (480 + 135) / 60 = 18962.5, rounded half-up once.
    assert shift["paid_minutes"] == 570
    assert shift["standard_minutes_paid"] == 480
    assert shift["overtime_minutes"] == 90
    assert shift["pay_cents"] == 18963
    assert shift["pay"] == "USD 189.63"
    pay = labour.shift_pay_cents(
        duration_minutes=61,
        break_minutes=0,
        standard_minutes=480,
        overtime_multiplier_bps=15000,
        hourly_rate_cents=1000,
    )
    assert pay["pay_cents"] == 1017  # 1000 * 61 / 60 = 1016.67 -> 1017


def test_shift_labour_policy_must_be_stated_explicitly(
    lconn: sqlite3.Connection,
) -> None:
    # No silent standard day or overtime premium: both policy values
    # are required arguments of the service, with no default.
    parameters = inspect.signature(labour.create_shift).parameters
    for name in ("standard_minutes", "overtime_multiplier_bps"):
        assert parameters[name].default is inspect.Parameter.empty, name
    make_worker(lconn)
    with pytest.raises(TypeError):
        labour.create_shift(  # type: ignore[call-arg]
            lconn,
            "W-01",
            starts_at="2026-12-26T06:00:00Z",
            ends_at="2026-12-26T16:00:00Z",
        )
    # A site with a shorter standard day and a quarter-time premium
    # states its own policy and gets exactly that: 570 paid minutes
    # is 450 plain plus 120 at 1.25x, so 1850 * 600 / 60 = 18500.
    shift = make_shift(lconn, standard_minutes=450, overtime_multiplier_bps=12500)
    assert shift["standard_minutes"] == 450
    assert shift["overtime_multiplier_bps"] == 12500
    assert shift["standard_minutes_paid"] == 450
    assert shift["overtime_minutes"] == 120
    assert shift["pay_cents"] == 18500


def test_shift_rate_snapshot_survives_pay_rise(lconn: sqlite3.Connection) -> None:
    make_worker(lconn)
    shift = make_shift(lconn)
    labour.update_worker(lconn, "W-01", hourly_rate_cents=3000)
    again = labour.get_shift(lconn, shift["id"])
    assert again["hourly_rate_cents"] == 1850
    assert again["pay_cents"] == shift["pay_cents"]


def test_shift_guards(lconn: sqlite3.Connection) -> None:
    make_worker(lconn)
    make_shift(lconn)
    with pytest.raises(ConflictError, match="overlapping"):
        make_shift(lconn, starts_at="2026-12-26T15:00:00Z", ends_at="2026-12-26T20:00:00Z")
    # Adjacent shifts are fine.
    make_shift(
        lconn,
        starts_at="2026-12-26T16:00:00Z",
        ends_at="2026-12-26T20:00:00Z",
        break_minutes=0,
    )
    with pytest.raises(ValidationError):
        make_shift(lconn, starts_at="2026-12-27T16:00:00Z", ends_at="2026-12-27T06:00:00Z")
    with pytest.raises(ValidationError, match="timezone"):
        make_shift(lconn, starts_at="2026-12-27T06:00:00", ends_at="2026-12-27T14:00:00")
    with pytest.raises(ValidationError, match="break"):
        make_shift(
            lconn,
            starts_at="2026-12-27T06:00:00Z",
            ends_at="2026-12-27T07:00:00Z",
            break_minutes=60,
        )
    with pytest.raises(ValidationError, match="overtime multiplier"):
        make_shift(
            lconn,
            starts_at="2026-12-27T06:00:00Z",
            ends_at="2026-12-27T14:00:00Z",
            overtime_multiplier_bps=9000,
        )
    with pytest.raises(NotFoundError):
        labour.get_shift(lconn, 999)


def test_task_lifecycle_and_actual_minutes(lconn: sqlite3.Connection) -> None:
    make_worker(lconn)
    shift = make_shift(lconn)
    task = make_task(
        lconn,
        reference_kind="order",
        reference_code="ord-1001",
        priority="high",
        window_start="2026-12-26T07:00:00Z",
        window_end="2026-12-26T08:00:00Z",
    )
    assert task["number"].startswith("TASK-")
    assert task["reference_code"] == "ORD-1001"
    assert task["status"] == "open"
    with pytest.raises(StateError):
        labour_tasks.start_task(lconn, task["id"])
    assigned = labour_tasks.assign_task(lconn, task["id"], "W-01", shift_id=shift["id"])
    assert assigned["status"] == "assigned"
    assert assigned["worker_code"] == "W-01"
    started = labour_tasks.start_task(lconn, task["id"], started_at="2026-12-26T07:05:00Z")
    assert started["status"] == "in_progress"
    done = labour_tasks.complete_task(lconn, task["id"], completed_at="2026-12-26T07:57:00Z")
    assert done["status"] == "done"
    assert done["actual_minutes"] == 52
    with pytest.raises(StateError):
        labour_tasks.cancel_task(lconn, task["id"])


def test_task_assignment_guards(lconn: sqlite3.Connection) -> None:
    make_worker(lconn)
    make_worker(lconn, "W-02", name="Lee Counter")
    labour.set_worker_status(lconn, "W-02", "suspended")
    shift = make_shift(lconn)
    windowed = make_task(
        lconn,
        window_start="2026-12-26T07:00:00Z",
        window_end="2026-12-26T08:00:00Z",
    )
    with pytest.raises(StateError, match="suspended"):
        labour_tasks.assign_task(lconn, windowed["id"], "W-02")
    make_worker(lconn, "W-03", name="Jo Loader")
    with pytest.raises(ValidationError, match="does not belong"):
        labour_tasks.assign_task(lconn, windowed["id"], "W-03", shift_id=shift["id"])
    labour_tasks.assign_task(lconn, windowed["id"], "W-01", shift_id=shift["id"])
    overlapping = make_task(
        lconn,
        title="Count A1",
        kind="count",
        window_start="2026-12-26T07:30:00Z",
        window_end="2026-12-26T08:30:00Z",
    )
    with pytest.raises(ConflictError, match="overlapping"):
        labour_tasks.assign_task(lconn, overlapping["id"], "W-01")
    adjacent = make_task(
        lconn,
        title="Count A2",
        kind="count",
        window_start="2026-12-26T08:00:00Z",
        window_end="2026-12-26T09:00:00Z",
    )
    labour_tasks.assign_task(lconn, adjacent["id"], "W-01")
    outside = make_task(
        lconn,
        title="Late pick",
        window_start="2026-12-26T15:30:00Z",
        window_end="2026-12-26T16:30:00Z",
    )
    with pytest.raises(ConflictError, match="does not cover"):
        labour_tasks.assign_task(lconn, outside["id"], "W-01", shift_id=shift["id"])


def test_one_in_progress_task_per_worker(lconn: sqlite3.Connection) -> None:
    make_worker(lconn)
    first = make_task(lconn)
    second = make_task(lconn, title="Pick ORD-1002")
    labour_tasks.assign_task(lconn, first["id"], "W-01")
    labour_tasks.assign_task(lconn, second["id"], "W-01")
    labour_tasks.start_task(lconn, first["id"], started_at="2026-12-26T07:00:00Z")
    with pytest.raises(ConflictError, match="in progress"):
        labour_tasks.start_task(lconn, second["id"], started_at="2026-12-26T07:10:00Z")
    labour_tasks.complete_task(
        lconn, first["id"], actual_minutes=40, completed_at="2026-12-26T07:40:00Z"
    )
    started = labour_tasks.start_task(lconn, second["id"], started_at="2026-12-26T07:41:00Z")
    assert started["status"] == "in_progress"


def test_task_unassign_cancel_and_validation(lconn: sqlite3.Connection) -> None:
    make_worker(lconn)
    task = make_task(lconn)
    labour_tasks.assign_task(lconn, task["id"], "W-01")
    opened = labour_tasks.unassign_task(lconn, task["id"])
    assert opened["status"] == "open"
    assert opened["worker_code"] == ""
    cancelled = labour_tasks.cancel_task(lconn, task["id"])
    assert cancelled["status"] == "cancelled"
    with pytest.raises(ValidationError):
        make_task(lconn, kind="fly")
    with pytest.raises(ValidationError):
        make_task(lconn, planned_minutes=0)
    with pytest.raises(ValidationError, match="together"):
        make_task(lconn, reference_kind="order")
    with pytest.raises(ValidationError, match="together"):
        make_task(lconn, window_start="2026-12-26T07:00:00Z")
    with pytest.raises(NotFoundError):
        labour_tasks.get_task(lconn, 999)


def test_complete_guards(lconn: sqlite3.Connection) -> None:
    make_worker(lconn)
    task = make_task(lconn)
    labour_tasks.assign_task(lconn, task["id"], "W-01")
    labour_tasks.start_task(lconn, task["id"], started_at="2026-12-26T07:00:00Z")
    with pytest.raises(ValidationError, match="before the task started"):
        labour_tasks.complete_task(lconn, task["id"], completed_at="2026-12-26T06:00:00Z")
    with pytest.raises(ValidationError, match="zero-length"):
        labour_tasks.complete_task(lconn, task["id"], completed_at="2026-12-26T07:00:00Z")
    done = labour_tasks.complete_task(
        lconn, task["id"], actual_minutes=5, completed_at="2026-12-26T07:00:00Z"
    )
    assert done["actual_minutes"] == 5


def test_reports_cost_throughput_aging(lconn: sqlite3.Connection) -> None:
    make_worker(lconn)
    make_worker(lconn, "W-02", name="Lee Counter", hourly_rate_cents=2000)
    make_shift(lconn)
    make_shift(
        lconn,
        "W-02",
        starts_at="2026-12-26T06:00:00Z",
        ends_at="2026-12-26T14:00:00Z",
        break_minutes=0,
    )
    cost = labour_reports.labour_cost(lconn, since="2026-12-26", until="2026-12-26")
    assert cost["shifts"] == 2
    # W-01: 18963 (see pay test). W-02: 480 paid at 2000/h = 16000.
    assert cost["pay_cents"] == 18963 + 16000
    assert [w["worker_code"] for w in cost["workers"]] == ["W-01", "W-02"]
    empty = labour_reports.labour_cost(lconn, since="2026-12-27", until="2026-12-27")
    assert empty["pay_cents"] == 0

    task = make_task(lconn)
    labour_tasks.assign_task(lconn, task["id"], "W-01")
    labour_tasks.start_task(lconn, task["id"], started_at="2026-12-26T07:00:00Z")
    labour_tasks.complete_task(
        lconn, task["id"], actual_minutes=54, completed_at="2026-12-26T07:54:00Z"
    )
    throughput = labour_reports.task_throughput(lconn, since="2026-12-26", until="2026-12-26")
    assert throughput["tasks"] == 1
    assert throughput["variance_minutes"] == 9
    assert throughput["by_worker"][0]["key"] == "W-01"
    assert throughput["by_worker"][0]["actual_vs_planned_bps"] == 12000
    assert throughput["by_kind"][0]["key"] == "pick"

    make_task(lconn, title="Unassigned count", kind="count")
    aging = labour_reports.unassigned_aging(lconn)
    assert aging["open_tasks"] == 1
    assert sum(aging["buckets"].values()) == 1
    with pytest.raises(ValidationError):
        labour_reports.labour_cost(lconn, since="2026-12-27", until="2026-12-26")
