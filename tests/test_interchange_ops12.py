"""Snapshot v17 completeness: report subscriptions and run ledger."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, transfer
from frostline import report_subscriptions as subs
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
ENTITIES = ("report_subscriptions", "report_subscription_runs")


def seed_ops12(conn: sqlite3.Connection) -> None:
    weekly = subs.create_subscription(
        conn,
        name="Weekly occupancy",
        report_kind="occupancy",
        cadence="weekly",
        weekday=0,
        send_time="06:00",
        format="csv",
        recipients=["ops@example.com", "finance@example.com"],
        at="2026-11-30T09:00:00Z",
        actor="ops",
    )
    subs.mark_run(conn, weekly["id"], at="2026-12-07T06:30:00Z", actor="ops")
    subs.mark_run(conn, weekly["id"], at="2026-12-14T07:00:00Z", note="sent to ops", actor="ops")
    monthly = subs.create_subscription(
        conn,
        name="Month-end valuation",
        report_kind="valuation",
        cadence="monthly",
        day_of_month=31,
        send_time="07:30",
        recipients=["finance@example.com"],
        at="2026-10-15T10:00:00Z",
        actor="lee",
    )
    subs.mark_run(conn, monthly["id"], at="2026-10-31T08:00:00Z", actor="lee")
    subs.mark_run(conn, monthly["id"], at="2026-11-30T08:00:00Z", actor="lee")
    daily = subs.create_subscription(
        conn,
        name="Daily dashboard",
        report_kind="dashboard",
        cadence="daily",
        send_time="06:00",
        recipients=["ops@example.com"],
        at="2026-08-01T05:00:00Z",
        actor="ops",
    )
    subs.pause_subscription(conn, daily["id"], at="2026-08-02T09:00:00Z", actor="ops")


def test_snapshot_v17_round_trip_ops12(conn: sqlite3.Connection) -> None:
    seed_ops12(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["report_subscriptions"] == 3
    assert snapshot["counts"]["report_subscription_runs"] == 4
    weekly = next(r for r in snapshot["report_subscriptions"] if r["name"] == "Weekly occupancy")
    assert weekly["weekday"] == 0
    assert weekly["day_of_month"] is None
    assert weekly["recipients"] == "ops@example.com,finance@example.com"
    assert weekly["next_due_at"] == "2026-12-21T06:00:00Z"
    assert weekly["last_run_at"] == "2026-12-14T07:00:00Z"

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["report_subscriptions"]["created"] == 3
        assert summary["counts"]["report_subscription_runs"]["created"] == 4

        restored = interchange.export_snapshot(fresh)
        for entity in ENTITIES:
            assert restored[entity] == snapshot[entity], entity

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["report_subscriptions"]["updated"] == 3
        assert converged["counts"]["report_subscription_runs"]["updated"] == 4

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["report_subscriptions"]["skipped"] == 3
        assert skipped["counts"]["report_subscription_runs"]["skipped"] == 4

        # A later snapshot ledgers the next run and advances the
        # subscription stamps with it, as mark_run does.
        later = copy.deepcopy(snapshot)
        row = next(r for r in later["report_subscriptions"] if r["name"] == "Weekly occupancy")
        row["next_due_at"] = "2026-12-28T06:00:00Z"
        row["last_run_at"] = "2026-12-21T06:30:00Z"
        row["updated_at"] = "2026-12-21T06:30:00Z"
        later["report_subscription_runs"].append(
            {
                "subscription_name": "Weekly occupancy",
                "period_start": "2026-12-14",
                "period_end": "2026-12-20",
                "format": "csv",
                "recipients": "ops@example.com,finance@example.com",
                "note": "",
                "ran_at": "2026-12-21T06:30:00Z",
                "ran_by": "ops",
            }
        )
        later["counts"]["report_subscription_runs"] += 1
        appended = interchange.import_snapshot(fresh, later, on_conflict="update")
        assert appended["applied"] is True, appended["errors"]
        assert appended["counts"]["report_subscription_runs"]["created"] == 1
    finally:
        fresh.close()


def test_snapshot_v16_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 16,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    for entity in ENTITIES:
        assert summary["counts"][entity]["created"] == 0


def _rejected(conn: sqlite3.Connection, snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is False
    return " ".join(error["error"] for error in summary["errors"])


def _rejected_fresh(snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, document)
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_ops12_subscription_guards(conn: sqlite3.Connection) -> None:
    seed_ops12(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def non_canonical_recipients(document: dict) -> None:
        row = next(r for r in document["report_subscriptions"] if r["name"] == "Weekly occupancy")
        row["recipients"] = "Ops@Example.com,ops@example.com"

    assert "recipients" in rejected(non_canonical_recipients)

    def daily_with_weekday(document: dict) -> None:
        row = next(r for r in document["report_subscriptions"] if r["name"] == "Daily dashboard")
        row["weekday"] = 1

    assert "daily" in rejected(daily_with_weekday)

    def due_on_wrong_weekday(document: dict) -> None:
        row = next(r for r in document["report_subscriptions"] if r["name"] == "Weekly occupancy")
        row["next_due_at"] = "2026-12-22T06:00:00Z"

    assert "not a weekly moment" in rejected(due_on_wrong_weekday)

    def due_inside_covered_period(document: dict) -> None:
        row = next(r for r in document["report_subscriptions"] if r["name"] == "Weekly occupancy")
        row["next_due_at"] = "2026-12-07T06:00:00Z"

    assert "ledger covers" in _rejected_fresh(snapshot, due_inside_covered_period)

    def stale_last_run(document: dict) -> None:
        row = next(r for r in document["report_subscriptions"] if r["name"] == "Weekly occupancy")
        row["last_run_at"] = "2026-12-07T06:30:00Z"

    assert "last_run_at" in _rejected_fresh(snapshot, stale_last_run)


def test_snapshot_ops12_run_guards(conn: sqlite3.Connection) -> None:
    seed_ops12(conn)
    snapshot = interchange.export_snapshot(conn)

    def missing_subscription(document: dict) -> None:
        document["report_subscription_runs"][0]["subscription_name"] = "Ghost report"

    assert "report subscription" in _rejected_fresh(snapshot, missing_subscription)

    def ran_before_period_finished(document: dict) -> None:
        row = next(
            r
            for r in document["report_subscription_runs"]
            if r["subscription_name"] == "Weekly occupancy" and r["period_start"] == "2026-11-30"
        )
        row["ran_at"] = "2026-12-06T23:00:00Z"

    assert "before its period had finished" in _rejected_fresh(snapshot, ran_before_period_finished)

    def overlapping_period(document: dict) -> None:
        document["report_subscription_runs"].append(
            {
                "subscription_name": "Weekly occupancy",
                "period_start": "2026-12-03",
                "period_end": "2026-12-06",
                "format": "csv",
                "recipients": "ops@example.com,finance@example.com",
                "note": "",
                "ran_at": "2026-12-08T06:30:00Z",
                "ran_by": "ops",
            }
        )
        document["counts"]["report_subscription_runs"] += 1

    assert "overlap" in _rejected_fresh(snapshot, overlapping_period)

    def rewrite_ledgered_run(document: dict) -> None:
        row = next(
            r
            for r in document["report_subscription_runs"]
            if r["subscription_name"] == "Weekly occupancy" and r["period_start"] == "2026-12-07"
        )
        row["note"] = "rewritten"

    assert "ledgered history" in _rejected(conn, snapshot, rewrite_ledgered_run)


def test_snapshot_ops12_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops12(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in ("report_subscription_runs", "report_subscriptions"):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    for entity in ENTITIES:
        assert exported[entity] == []
    with pytest.raises(ValidationError, match="report_subscriptions"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="report_subscriptions"):
        transfer.export_csv(conn, "report_subscriptions")


def test_ops12_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops12(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "report_subscription_incoherent" not in names
    assert "report_subscription_due_overdue" in names
    assert "report_subscription_paused_stale" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["report_subscriptions_alerts"]["status"] == "degraded"
    assert checks["report_subscriptions_alerts"]["due_overdue"] == 1
    assert checks["report_subscriptions_alerts"]["paused_stale"] == 1

    for entity in ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
    subscriptions_csv = transfer.export_csv(conn, "report_subscriptions")
    assert "Weekly occupancy,occupancy,weekly,0,,06:00,csv" in subscriptions_csv
    runs_csv = transfer.export_csv(conn, "report_subscription_runs")
    assert "Weekly occupancy,2026-11-30,2026-12-06,csv" in runs_csv

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE report_subscription_runs SET period_start = '2026-10-15'
            WHERE period_start = '2026-10-31';
        UPDATE report_subscriptions SET last_run_at = ''
            WHERE name = 'Weekly occupancy';
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "report_subscription_incoherent" in names
