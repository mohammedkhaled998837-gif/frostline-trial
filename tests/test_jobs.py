"""Service tests for the scheduled jobs registry."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import jobs
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.jobs_schema import apply_jobs_schema

CREATED = "2026-12-26T00:00:00Z"


@pytest.fixture()
def jconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_jobs_schema(conn)
    yield conn


def _backup(conn: sqlite3.Connection, **overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "command_label": "backup --full",
        "interval_minutes": 1440,
        "at": CREATED,
    }
    kwargs.update(overrides)
    return jobs.create_job(conn, "nightly backup", **kwargs)  # type: ignore[arg-type]


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("scheduled_job_runs", "scheduled_jobs"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="scheduled job tables are missing"):
        jobs.create_job(conn, "nightly backup", command_label="backup", interval_minutes=60)
    apply_jobs_schema(conn)
    apply_jobs_schema(conn)  # second apply is a no-op
    assert _backup(conn)["name"] == "nightly backup"


def test_create_defaults_and_audit(jconn: sqlite3.Connection) -> None:
    created = _backup(jconn, description="Full warehouse backup", actor="ops")
    assert created["enabled"] is True
    assert created["next_run_at"] == "2026-12-27T00:00:00Z"  # one interval out
    assert created["last_run_at"] == "" and created["last_status"] == ""
    assert created["total_runs"] == 0 and created["consecutive_failures"] == 0
    assert jobs.get_job(jconn, "NIGHTLY BACKUP")["command_label"] == "backup --full"
    audit = jconn.execute("SELECT action FROM audit_log WHERE entity = 'scheduled_job'").fetchall()
    assert [entry["action"] for entry in audit] == ["job.created"]


def test_create_validation_and_unique_name(jconn: sqlite3.Connection) -> None:
    for bad_name in ("", "   ", "x" * 121, "bad\nname"):
        with pytest.raises(ValidationError, match="name"):
            jobs.create_job(jconn, bad_name, command_label="backup", interval_minutes=60)
    with pytest.raises(ValidationError, match="command_label"):
        jobs.create_job(jconn, "ok", command_label="  ", interval_minutes=60)
    for bad_interval in (0, -5, 525601):
        with pytest.raises(ValidationError, match="interval_minutes must be between"):
            jobs.create_job(jconn, "ok", command_label="backup", interval_minutes=bad_interval)
    with pytest.raises(ValidationError, match="interval_minutes must be a whole number"):
        jobs.create_job(jconn, "ok", command_label="backup", interval_minutes=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="enabled must be true or false"):
        jobs.create_job(jconn, "ok", command_label="backup", interval_minutes=60, enabled=1)  # type: ignore[arg-type]
    _backup(jconn)
    # Case and spacing variants are the same job, not a second one.
    with pytest.raises(ConflictError, match="already exists"):
        jobs.create_job(jconn, "Nightly  Backup", command_label="backup", interval_minutes=60)


def test_due_list_order_and_overdue(jconn: sqlite3.Connection) -> None:
    _backup(jconn)
    jobs.create_job(
        jconn,
        "expiry sweep",
        command_label="sweep",
        interval_minutes=60,
        start_at="2026-12-26T01:00:00Z",
        at=CREATED,
    )
    jobs.create_job(
        jconn,
        "paused job",
        command_label="idle",
        interval_minutes=60,
        enabled=False,
        start_at="2026-12-26T00:30:00Z",
        at=CREATED,
    )
    assert jobs.due_jobs(jconn, at="2026-12-26T00:59:00Z") == []
    due = jobs.due_jobs(jconn, at="2026-12-26T03:30:00Z")
    assert [entry["name"] for entry in due] == ["expiry sweep"]  # disabled excluded
    assert due[0]["overdue_seconds"] == 9000
    assert due[0]["missed_intervals"] == 2
    # Exactly at the moment is due, with zero overdue.
    due = jobs.due_jobs(jconn, at="2026-12-27T00:00:00Z")
    assert [entry["name"] for entry in due] == ["expiry sweep", "nightly backup"]
    assert due[1]["overdue_seconds"] == 0 and due[1]["missed_intervals"] == 0
    with pytest.raises(ValidationError):
        jobs.due_jobs(jconn, at="not-a-time")


def test_mark_run_advances_and_ledgers(jconn: sqlite3.Connection) -> None:
    _backup(jconn)
    run = jobs.mark_run(
        jconn,
        "nightly backup",
        started_at="2026-12-27T00:00:00Z",
        duration_seconds=312,
        actor="cron",
    )
    assert run["status"] == "success" and run["manual"] is False
    assert run["finished_at"] == "2026-12-27T00:05:12Z"
    assert run["next_run_at"] == "2026-12-28T00:00:00Z"  # phase kept
    job = jobs.get_job(jconn, "nightly backup")
    assert job["last_run_at"] == "2026-12-27T00:05:12Z"
    assert job["last_status"] == "success" and job["total_runs"] == 1
    assert jobs.due_jobs(jconn, at="2026-12-27T12:00:00Z") == []
    runs = jobs.list_runs(jconn, name="NIGHTLY BACKUP")
    assert [(entry["id"], entry["ran_by"]) for entry in runs] == [(run["id"], "cron")]


def test_late_run_settles_missed_intervals_once(jconn: sqlite3.Connection) -> None:
    jobs.create_job(
        jconn,
        "hourly check",
        command_label="check",
        interval_minutes=60,
        start_at="2026-12-26T01:00:00Z",
        at=CREATED,
    )
    # Down for a day: one catch-up run, next moment strictly after.
    run = jobs.mark_run(jconn, "hourly check", finished_at="2026-12-27T01:30:00Z")
    assert run["next_run_at"] == "2026-12-27T02:00:00Z"
    # A second poller marking the same settled moment is refused.
    with pytest.raises(StateError, match="not due until"):
        jobs.mark_run(jconn, "hourly check", finished_at="2026-12-27T01:35:00Z")


def test_mark_run_refusals(jconn: sqlite3.Connection) -> None:
    _backup(jconn)
    with pytest.raises(StateError, match="not due until"):
        jobs.mark_run(jconn, "nightly backup", finished_at="2026-12-26T12:00:00Z")
    with pytest.raises(ValidationError, match="status must be one of"):
        jobs.mark_run(jconn, "nightly backup", status="ok", finished_at="2026-12-27T00:00:00Z")
    with pytest.raises(ValidationError, match="before the job was created"):
        jobs.mark_run(
            jconn,
            "nightly backup",
            started_at="2026-12-25T23:00:00Z",
            finished_at="2026-12-27T00:00:00Z",
            manual=True,
        )
    with pytest.raises(ValidationError, match="disagrees"):
        jobs.mark_run(
            jconn,
            "nightly backup",
            started_at="2026-12-27T00:00:00Z",
            finished_at="2026-12-27T00:10:00Z",
            duration_seconds=60,
        )
    with pytest.raises(ValidationError, match="is before started_at"):
        jobs.mark_run(
            jconn,
            "nightly backup",
            started_at="2026-12-27T01:00:00Z",
            finished_at="2026-12-27T00:00:00Z",
        )
    with pytest.raises(NotFoundError, match="scheduled job"):
        jobs.mark_run(jconn, "ghost", finished_at="2026-12-27T00:00:00Z")
    assert jobs.list_runs(jconn) == []  # refusals ledger nothing
    # Manual early run is allowed and resets the cadence.
    run = jobs.mark_run(jconn, "nightly backup", finished_at="2026-12-26T12:00:00Z", manual=True)
    assert run["manual"] is True
    assert run["next_run_at"] == "2026-12-27T12:00:00Z"
    # The ledger is a sequence: no run may start inside the last one.
    with pytest.raises(ValidationError, match="before the previous run"):
        jobs.mark_run(
            jconn,
            "nightly backup",
            started_at="2026-12-26T11:00:00Z",
            finished_at="2026-12-27T12:00:00Z",
        )


def test_failure_streak_and_counters(jconn: sqlite3.Connection) -> None:
    jobs.create_job(
        jconn,
        "expiry sweep",
        command_label="sweep",
        interval_minutes=60,
        start_at="2026-12-26T01:00:00Z",
        at=CREATED,
    )
    first = jobs.mark_run(
        jconn, "expiry sweep", status="failure", finished_at="2026-12-26T01:02:00Z", note="offline"
    )
    assert first["consecutive_failures"] == 1
    second = jobs.mark_run(
        jconn, "expiry sweep", status="FAILURE", finished_at="2026-12-26T02:01:00Z"
    )
    assert second["consecutive_failures"] == 2
    third = jobs.mark_run(jconn, "expiry sweep", finished_at="2026-12-26T03:00:00Z")
    assert third["consecutive_failures"] == 0
    job = jobs.get_job(jconn, "expiry sweep")
    assert job["total_runs"] == 3 and job["total_failures"] == 2
    assert job["last_status"] == "success"
    failures = jobs.list_runs(jconn, status="failure")
    assert [entry["note"] for entry in failures] == ["", "offline"]  # newest first


def test_disable_enable_skips_missed(jconn: sqlite3.Connection) -> None:
    _backup(jconn)
    disabled = jobs.disable_job(jconn, "nightly backup", at="2026-12-26T06:00:00Z", actor="ops")
    assert disabled["enabled"] is False
    again = jobs.disable_job(jconn, "nightly backup", at="2026-12-26T07:00:00Z")
    assert again["updated_at"] == disabled["updated_at"]  # idempotent, no restamp
    assert jobs.due_jobs(jconn, at="2026-12-28T00:00:00Z") == []
    with pytest.raises(StateError, match="is disabled"):
        jobs.mark_run(jconn, "nightly backup", finished_at="2026-12-28T00:00:00Z")
    # Re-enabling after the moment passed skips, never bursts.
    enabled = jobs.enable_job(jconn, "nightly backup", at="2026-12-28T00:00:00Z")
    assert enabled["enabled"] is True
    assert enabled["next_run_at"] == "2026-12-29T00:00:00Z"
    audit = jconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'scheduled_job' ORDER BY id"
    ).fetchall()
    assert [entry["action"] for entry in audit] == ["job.created", "job.disabled", "job.enabled"]


def test_update_rephases_interval(jconn: sqlite3.Connection) -> None:
    _backup(jconn)
    jobs.mark_run(jconn, "nightly backup", finished_at="2026-12-27T00:05:00Z")
    updated = jobs.update_job(
        jconn, "nightly backup", interval_minutes=720, at="2026-12-27T06:00:00Z", actor="ops"
    )
    assert updated["changed"] == ["interval_minutes"]
    # Anchored on the last run, one new interval out.
    assert updated["next_run_at"] == "2026-12-27T12:05:00Z"
    again = jobs.update_job(
        jconn, "nightly backup", interval_minutes=720, at="2026-12-27T07:00:00Z"
    )
    assert again["changed"] == []
    relabelled = jobs.update_job(jconn, "nightly backup", command_label="backup --incremental")
    assert relabelled["changed"] == ["command_label"]
    assert relabelled["next_run_at"] == "2026-12-27T12:05:00Z"  # label keeps phase
    with pytest.raises(NotFoundError, match="scheduled job"):
        jobs.update_job(jconn, "ghost", interval_minutes=60)


def test_list_jobs_and_runs_pagination(jconn: sqlite3.Connection) -> None:
    _backup(jconn)
    jobs.create_job(
        jconn, "expiry sweep", command_label="sweep", interval_minutes=60, enabled=False, at=CREATED
    )
    assert [entry["name"] for entry in jobs.list_jobs(jconn)] == [
        "expiry sweep",
        "nightly backup",
    ]
    assert [entry["name"] for entry in jobs.list_jobs(jconn, enabled=True)] == ["nightly backup"]
    assert [entry["name"] for entry in jobs.list_jobs(jconn, enabled=False)] == ["expiry sweep"]
    for hour in (0, 1, 2):
        jobs.mark_run(
            jconn,
            "nightly backup",
            finished_at=f"2026-12-{27 + hour}T00:00:00Z",
            duration_seconds=60,
        )
    page = jobs.list_runs(jconn, limit=2)
    assert [entry["finished_at"] for entry in page] == [
        "2026-12-29T00:00:00Z",
        "2026-12-28T00:00:00Z",
    ]
    rest = jobs.list_runs(jconn, limit=2, offset=2)
    assert [entry["finished_at"] for entry in rest] == ["2026-12-27T00:00:00Z"]
    with pytest.raises(ValidationError):
        jobs.list_runs(jconn, status="ok")
