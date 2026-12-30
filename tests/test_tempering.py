"""Service tests for tempering / blast-freeze jobs."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import tempering, tempering_reports
from frostline.errors import (
    CapacityError,
    DatabaseError,
    InsufficientStockError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.tempering_schema import apply_tempering_schema
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)

START = "2026-12-20T06:00:00Z"


@pytest.fixture()
def seeded(conn: sqlite3.Connection) -> Iterator[dict[str, int]]:
    apply_tempering_schema(conn)
    blast_id = seed_chamber(
        conn,
        "BLAST-1",
        kind="blast",
        temp_min_milli=-40_000,
        temp_max_milli=-30_000,
        target_milli=-35_000,
    )
    seed_chamber(
        conn,
        "CHILL-1",
        kind="chiller",
        temp_min_milli=-5_000,
        temp_max_milli=5_000,
        target_milli=0,
    )
    freezer_id = seed_chamber(conn, "FZ-01")
    location_id = seed_location(conn, freezer_id, "FZ-01-A1")
    acme_id = seed_customer(conn, "ACME")
    peas_id = seed_product(conn, acme_id, "PEAS")
    lot_id = seed_lot(conn, peas_id, "LOT-1")
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=100)
    beef_id = seed_product(conn, acme_id, "BEEF")
    beef_lot_id = seed_lot(conn, beef_id, "LOT-9")
    seed_stock_row(conn, lot_id=beef_lot_id, location_id=location_id, qty=50)
    beta_id = seed_customer(conn, "BETA")
    corn_id = seed_product(conn, beta_id, "CORN")
    beta_lot_id = seed_lot(conn, corn_id, "LOT-2")
    seed_stock_row(conn, lot_id=beta_lot_id, location_id=location_id, qty=80)
    yield {
        "blast_id": blast_id,
        "location_id": location_id,
        "lot_id": lot_id,
        "beef_lot_id": beef_lot_id,
        "beta_lot_id": beta_lot_id,
    }


def schedule_blast(
    conn: sqlite3.Connection, lot_id: int, units: int = 40, **overrides: object
) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "kind": "blast_freeze",
        "chamber_code": "BLAST-1",
        "lines": [(lot_id, units)],
        "target_core_milli": -18_000,
        "planned_minutes": 240,
        "scheduled_start_at": START,
        "rate_cents_per_unit_hour": 12,
    }
    kwargs.update(overrides)
    return tempering.schedule_job(conn, **kwargs)  # type: ignore[arg-type]


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    # Simulate a pre-migration database: current schema creates the
    # tempering tables, so drop them to exercise the guard.
    conn.execute("DROP TABLE tempering_job_lines")
    conn.execute("DROP TABLE tempering_jobs")
    conn.execute("DROP TABLE tempering_chamber_limits")
    conn.commit()
    with pytest.raises(DatabaseError):
        tempering_reports.list_jobs(conn)
    apply_tempering_schema(conn)
    apply_tempering_schema(conn)  # idempotent
    assert tempering_reports.list_jobs(conn) == []
    conn.execute("DROP TABLE tempering_job_lines")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_tempering_schema(conn)


def test_schedule_blast_job(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    job = schedule_blast(conn, seeded["lot_id"])
    assert re.fullmatch(r"JOB-\d{4}-0001", str(job["number"]))
    assert job["status"] == "scheduled"
    assert job["customer_code"] == "ACME"
    assert job["total_units"] == 40
    assert job["target_core"] == "-18.0C"
    assert job["scheduled_end_at"] == "2026-12-20T10:00:00Z"
    assert job["lines"][0]["lot_code"] == "LOT-1"  # type: ignore[index]
    audit = conn.execute("SELECT action FROM audit_log WHERE entity = 'tempering_job'").fetchall()
    assert [row["action"] for row in audit] == ["tempering.schedule"]


def test_chamber_kind_must_suit_job(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="freezer chamber"):
        schedule_blast(conn, seeded["lot_id"], chamber_code="FZ-01")
    with pytest.raises(ValidationError, match="blast chamber"):
        tempering.schedule_job(
            conn,
            kind="temper",
            chamber_code="BLAST-1",
            lines=[(seeded["beef_lot_id"], 10)],
            target_core_milli=-2_000,
            planned_minutes=720,
            scheduled_start_at=START,
        )


def test_chamber_capability_and_target_rules(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    with pytest.raises(ValidationError, match="only reaches"):
        schedule_blast(conn, seeded["lot_id"], target_core_milli=-45_000)
    with pytest.raises(ValidationError, match=r"below 0\.0C"):
        schedule_blast(conn, seeded["lot_id"], target_core_milli=0)
    with pytest.raises(ValidationError, match="outside chamber"):
        tempering.schedule_job(
            conn,
            kind="temper",
            chamber_code="CHILL-1",
            lines=[(seeded["beef_lot_id"], 10)],
            target_core_milli=-18_000,
            planned_minutes=720,
            scheduled_start_at=START,
        )


def test_inactive_chamber_refused(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    conn.execute("UPDATE chambers SET status = 'maintenance' WHERE code = 'BLAST-1'")
    conn.commit()
    with pytest.raises(StateError, match="maintenance"):
        schedule_blast(conn, seeded["lot_id"])


def test_line_validation(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="at least one lot line"):
        schedule_blast(conn, seeded["lot_id"], lines=[])
    with pytest.raises(ValidationError, match="appears twice"):
        schedule_blast(
            conn, seeded["lot_id"], lines=[(seeded["lot_id"], 10), (seeded["lot_id"], 5)]
        )
    with pytest.raises(ValidationError, match="one customer"):
        schedule_blast(
            conn,
            seeded["lot_id"],
            lines=[(seeded["lot_id"], 10), (seeded["beta_lot_id"], 10)],
        )
    with pytest.raises(NotFoundError):
        schedule_blast(conn, 999_999)
    with pytest.raises(ValidationError):
        schedule_blast(conn, seeded["lot_id"], planned_minutes=0)
    with pytest.raises(ValidationError):
        schedule_blast(conn, seeded["lot_id"], scheduled_start_at="2026-12-20T06:00:00")


def test_units_committed_until_cancel(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    first = schedule_blast(conn, seeded["lot_id"], units=60)
    with pytest.raises(InsufficientStockError) as excinfo:
        schedule_blast(conn, seeded["lot_id"], units=50)
    assert excinfo.value.available == 40
    tempering.cancel_job(conn, str(first["number"]), reason="plan changed")
    second = schedule_blast(conn, seeded["lot_id"], units=50)
    assert second["status"] == "scheduled"
    cancelled = tempering_reports.get_job(conn, str(first["number"]))
    assert cancelled["status"] == "cancelled"
    assert cancelled["failure_reason"] == "plan changed"


def test_reserved_units_not_available(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    conn.execute("UPDATE stock SET reserved_units = 70 WHERE lot_id = ?", (seeded["lot_id"],))
    conn.commit()
    with pytest.raises(InsufficientStockError) as excinfo:
        schedule_blast(conn, seeded["lot_id"], units=40)
    assert excinfo.value.available == 30


def test_non_available_lot_refused(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    conn.execute("UPDATE lots SET status = 'quarantine' WHERE id = ?", (seeded["lot_id"],))
    conn.commit()
    with pytest.raises(StateError, match="quarantine"):
        schedule_blast(conn, seeded["lot_id"])


def test_start_window_and_grace(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    job = schedule_blast(conn, seeded["lot_id"])
    with pytest.raises(StateError, match="more than 30 minutes early"):
        tempering.start_job(conn, str(job["number"]), at="2026-12-20T05:00:00Z")
    started = tempering.start_job(conn, str(job["number"]), at="2026-12-20T05:45:00Z")
    assert started["status"] == "running"
    with pytest.raises(StateError, match="only scheduled jobs start"):
        tempering.start_job(conn, str(job["number"]), at=START)


def test_capacity_limit_default_and_configured(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    first = schedule_blast(conn, seeded["lot_id"], units=30)
    second = schedule_blast(conn, seeded["lot_id"], units=30)
    tempering.start_job(conn, str(first["number"]), at=START)
    limit = tempering_reports.chamber_limit(conn, "BLAST-1")
    assert limit["max_concurrent_jobs"] == 1
    assert limit["configured"] is False
    assert limit["running_jobs"] == 1
    with pytest.raises(CapacityError, match="limit is 1"):
        tempering.start_job(conn, str(second["number"]), at=START)
    updated = tempering_reports.set_chamber_limit(conn, "BLAST-1", max_concurrent_jobs=2)
    assert updated["configured"] is True
    assert updated["max_concurrent_jobs"] == 2
    assert tempering.start_job(conn, str(second["number"]), at=START)["status"] == "running"
    with pytest.raises(ValidationError):
        tempering_reports.set_chamber_limit(conn, "BLAST-1", max_concurrent_jobs=0)


def test_start_rechecks_stock(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    job = schedule_blast(conn, seeded["lot_id"], units=40)
    conn.execute("UPDATE stock SET qty_units = 25 WHERE lot_id = ?", (seeded["lot_id"],))
    conn.commit()
    with pytest.raises(InsufficientStockError):
        tempering.start_job(conn, str(job["number"]), at=START)


def test_complete_blast_bills_started_hours(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    job = schedule_blast(conn, seeded["lot_id"], units=40)
    tempering.start_job(conn, str(job["number"]), at=START)
    done = tempering.complete_job(
        conn,
        str(job["number"]),
        achieved_core_milli=-19_500,
        at="2026-12-20T07:01:00Z",
    )
    assert done["status"] == "completed"
    assert done["actual_minutes"] == 61
    assert done["charge_cents"] == 40 * 12 * 2
    assert done["charge"] == "USD 9.60"
    assert done["achieved_core"] == "-19.5C"


def test_complete_blast_miss_fails_and_quarantines(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    job = schedule_blast(conn, seeded["lot_id"], units=40)
    tempering.start_job(conn, str(job["number"]), at=START)
    done = tempering.complete_job(
        conn,
        str(job["number"]),
        achieved_core_milli=-12_000,
        at="2026-12-20T09:00:00Z",
    )
    assert done["status"] == "failed"
    assert "did not reach" in str(done["failure_reason"])
    assert done["charge_cents"] == 0
    assert done["quality_hold"] is True
    assert done["lines"][0]["lot_quarantined"] is True  # type: ignore[index]
    lot_status = conn.execute(
        "SELECT status FROM lots WHERE id = ?", (seeded["lot_id"],)
    ).fetchone()["status"]
    assert lot_status == "quarantine"


def test_temper_tolerance_band(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    job = tempering.schedule_job(
        conn,
        kind="temper",
        chamber_code="CHILL-1",
        lines=[(seeded["beef_lot_id"], 25)],
        target_core_milli=-2_000,
        planned_minutes=720,
        scheduled_start_at=START,
        rate_cents_per_unit_hour=3,
    )
    assert job["tolerance_milli"] == 2_000
    tempering.start_job(conn, str(job["number"]), at=START)
    done = tempering.complete_job(
        conn,
        str(job["number"]),
        achieved_core_milli=-3_900,
        at="2026-12-20T18:00:00Z",
    )
    assert done["status"] == "completed"
    assert done["charge_cents"] == 25 * 3 * 12

    second = tempering.schedule_job(
        conn,
        kind="temper",
        chamber_code="CHILL-1",
        lines=[(seeded["beef_lot_id"], 10)],
        target_core_milli=-2_000,
        planned_minutes=720,
        scheduled_start_at=START,
    )
    tempering.start_job(conn, str(second["number"]), at=START)
    missed = tempering.complete_job(
        conn,
        str(second["number"]),
        achieved_core_milli=1_500,
        at="2026-12-20T18:00:00Z",
    )
    assert missed["status"] == "failed"
    assert "outside the temper band" in str(missed["failure_reason"])


def test_fail_and_cancel_state_rules(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    job = schedule_blast(conn, seeded["lot_id"])
    with pytest.raises(StateError, match="only running jobs fail"):
        tempering.fail_job(conn, str(job["number"]), reason="trip", at=START)
    with pytest.raises(StateError, match="only running jobs complete"):
        tempering.complete_job(conn, str(job["number"]), achieved_core_milli=-20_000, at=START)
    tempering.start_job(conn, str(job["number"]), at=START)
    with pytest.raises(StateError, match="only scheduled jobs cancel"):
        tempering.cancel_job(conn, str(job["number"]))
    with pytest.raises(ValidationError, match="failure reason"):
        tempering.fail_job(conn, str(job["number"]), reason="  ", at=START)
    failed = tempering.fail_job(
        conn,
        str(job["number"]),
        reason="compressor trip",
        at="2026-12-20T08:00:00Z",
    )
    assert failed["status"] == "failed"
    assert failed["quality_hold"] is True


def test_finish_before_start_and_future_rejected(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    job = schedule_blast(conn, seeded["lot_id"])
    with pytest.raises(ValidationError, match="in the future"):
        tempering.start_job(conn, str(job["number"]), at="2999-01-01T00:00:00Z")
    tempering.start_job(conn, str(job["number"]), at=START)
    with pytest.raises(ValidationError, match="before the start"):
        tempering.complete_job(
            conn,
            str(job["number"]),
            achieved_core_milli=-20_000,
            at="2026-12-20T05:00:00Z",
        )


def test_list_filters_and_unknown_job(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    schedule_blast(conn, seeded["lot_id"], units=20)
    tempering.schedule_job(
        conn,
        kind="temper",
        chamber_code="CHILL-1",
        lines=[(seeded["beef_lot_id"], 10)],
        target_core_milli=-2_000,
        planned_minutes=60,
        scheduled_start_at=START,
    )
    assert len(tempering_reports.list_jobs(conn)) == 2
    assert len(tempering_reports.list_jobs(conn, kind="temper")) == 1
    assert len(tempering_reports.list_jobs(conn, chamber_code="BLAST-1")) == 1
    assert len(tempering_reports.list_jobs(conn, customer_code="ACME")) == 2
    assert len(tempering_reports.list_jobs(conn, open_only=True)) == 2
    with pytest.raises(NotFoundError):
        tempering_reports.get_job(conn, "JOB-2026-9999")


def test_reports_outcomes_utilization_overdue(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    done_job = schedule_blast(conn, seeded["lot_id"], units=40)
    tempering.start_job(conn, str(done_job["number"]), at=START)
    tempering.complete_job(
        conn,
        str(done_job["number"]),
        achieved_core_milli=-20_000,
        at="2026-12-20T08:00:00Z",
    )
    failed_job = schedule_blast(conn, seeded["beef_lot_id"], units=10)
    tempering.start_job(conn, str(failed_job["number"]), at="2026-12-20T08:00:00Z")
    tempering.fail_job(
        conn,
        str(failed_job["number"]),
        reason="door left open",
        at="2026-12-20T09:00:00Z",
    )
    running_job = schedule_blast(conn, seeded["lot_id"], units=10)
    tempering.start_job(conn, str(running_job["number"]), at="2026-12-20T09:00:00Z")

    outcomes = tempering_reports.job_outcomes(
        conn, period_start="2026-12-20", period_end="2026-12-20"
    )
    assert outcomes["completed"] == 1
    assert outcomes["failed"] == 1
    assert outcomes["completion_basis_points"] == 5_000
    assert outcomes["charge_cents"] == 40 * 12 * 2
    assert outcomes["units"] == 50
    assert outcomes["average_actual_minutes"] == 120
    assert outcomes["by_kind"][0]["kind"] == "blast_freeze"

    utilization = tempering_reports.chamber_utilization(
        conn, period_start="2026-12-20", period_end="2026-12-20"
    )
    blast = next(row for row in utilization if row["chamber_code"] == "BLAST-1")
    # 120 + 60 finished minutes, running job counts to period end:
    # 09:00 -> midnight = 900 minutes.
    assert blast["busy_minutes"] == 120 + 60 + 900
    assert blast["capacity_minutes"] == 1_440
    assert blast["jobs_completed"] == 1
    assert blast["jobs_failed"] == 1

    overdue = tempering_reports.overdue_jobs(conn, as_of="2026-12-20T12:00:00Z")
    assert [row["number"] for row in overdue] == [running_job["number"]]
    assert overdue[0]["minutes_overdue"] == 120
    assert tempering_reports.overdue_jobs(conn, as_of="2026-12-20T09:30:00Z") == []

    with pytest.raises(ValidationError, match="before period start"):
        tempering_reports.job_outcomes(conn, period_start="2026-12-21", period_end="2026-12-20")
