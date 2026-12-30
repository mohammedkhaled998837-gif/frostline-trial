"""Snapshot v20 completeness: message templates and scheduled jobs."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, jobs, observability, templates, transfer
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
ENTITIES = (
    "message_templates",
    "message_template_versions",
    "scheduled_jobs",
    "scheduled_job_runs",
)


def seed_ops15(conn: sqlite3.Connection) -> None:
    templates.create_template(
        conn,
        "excursion-alert",
        "email",
        subject="Chamber {chamber} is warm",
        body="Chamber {chamber} is at {temperature} C.",
        description="Excursion alert email",
        actor="ops",
    )
    templates.revise_template(
        conn,
        "excursion-alert",
        "email",
        body="Chamber {chamber} is at {temperature} C, above {limit} C.",
        note="add the limit",
        actor="lee",
    )
    templates.rollback_template(conn, "excursion-alert", "email", version=1, actor="ops")
    templates.create_template(
        conn,
        "excursion-alert",
        "sms",
        body="Chamber {chamber} warm: {temperature} C",
        actor="ops",
    )
    templates.archive_template(conn, "excursion-alert", "sms", actor="ops")

    jobs.create_job(
        conn,
        "nightly backup",
        command_label="frostline backup create",
        interval_minutes=1440,
        description="Nightly database backup",
        at="2026-12-23T06:00:00Z",
        actor="ops",
    )
    jobs.mark_run(
        conn,
        "nightly backup",
        status="success",
        started_at="2026-12-24T06:00:00Z",
        finished_at="2026-12-24T06:05:00Z",
        at="2026-12-24T06:05:00Z",
        actor="cron",
    )
    jobs.mark_run(
        conn,
        "nightly backup",
        status="failure",
        started_at="2026-12-25T06:00:00Z",
        finished_at="2026-12-25T06:01:00Z",
        note="disk full",
        at="2026-12-25T06:01:00Z",
        actor="cron",
    )
    jobs.mark_run(
        conn,
        "nightly backup",
        status="failure",
        started_at="2026-12-26T06:00:00Z",
        finished_at="2026-12-26T06:02:00Z",
        at="2026-12-26T06:02:00Z",
        actor="cron",
    )
    jobs.create_job(
        conn,
        "expiry sweep",
        command_label="frostline expiry sweep",
        interval_minutes=60,
        at="2026-12-26T06:00:00Z",
        actor="ops",
    )
    jobs.disable_job(conn, "expiry sweep", at="2026-12-26T06:30:00Z", actor="ops")


def test_snapshot_v20_round_trip_ops15(conn: sqlite3.Connection) -> None:
    seed_ops15(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["message_templates"] == 2
    assert snapshot["counts"]["message_template_versions"] == 3
    assert snapshot["counts"]["scheduled_jobs"] == 2
    assert snapshot["counts"]["scheduled_job_runs"] == 3

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        for entity, created in (
            ("message_templates", 2),
            ("message_template_versions", 3),
            ("scheduled_jobs", 2),
            ("scheduled_job_runs", 3),
        ):
            assert summary["counts"][entity]["created"] == created, entity

        restored = interchange.export_snapshot(fresh)
        for entity in ENTITIES:
            assert restored[entity] == snapshot[entity], entity
        # The rollback pointer and archived status travelled.
        email = templates.get_template(fresh, "excursion-alert", "email")
        assert email["current_version"] == 1
        assert len(email["versions"]) == 2
        assert templates.get_template(fresh, "excursion-alert", "sms")["status"] == "archived"
        backup = jobs.get_job(fresh, "nightly backup")
        assert backup["total_runs"] == 3
        assert backup["consecutive_failures"] == 2
        assert backup["next_run_at"] == "2026-12-27T06:00:00Z"

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["message_templates"]["updated"] == 2
        assert converged["counts"]["message_template_versions"]["updated"] == 3
        assert converged["counts"]["scheduled_jobs"]["updated"] == 2
        assert converged["counts"]["scheduled_job_runs"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["message_templates"]["skipped"] == 2
        assert skipped["counts"]["scheduled_job_runs"]["skipped"] == 3
    finally:
        fresh.close()


def test_snapshot_v19_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 19,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    for entity in ENTITIES:
        assert summary["counts"][entity]["created"] == 0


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


def test_snapshot_ops15_template_guards(conn: sqlite3.Connection) -> None:
    seed_ops15(conn)
    snapshot = interchange.export_snapshot(conn)

    def placeholders_mismatch(document: dict) -> None:
        document["message_template_versions"][0]["placeholders"] = '["chamber"]'

    assert "do not match its wording" in _rejected_fresh(snapshot, placeholders_mismatch)

    def sms_subject(document: dict) -> None:
        row = next(
            r for r in document["message_template_versions"] if r["template_channel"] == "sms"
        )
        row["subject"] = "Warm"

    assert "sms templates have no subject" in _rejected_fresh(snapshot, sms_subject)

    def current_missing(document: dict) -> None:
        document["message_templates"][0]["current_version"] = 9

    assert "names no saved version" in _rejected_fresh(snapshot, current_missing)

    def version_gap(document: dict) -> None:
        document["message_template_versions"] = [
            r
            for r in document["message_template_versions"]
            if not (r["template_channel"] == "email" and r["version"] == 1)
        ]
        document["counts"]["message_template_versions"] -= 1

    assert "not contiguous" in _rejected_fresh(snapshot, version_gap)

    def missing_template(document: dict) -> None:
        document["message_templates"] = [
            r for r in document["message_templates"] if r["channel"] != "sms"
        ]
        document["counts"]["message_templates"] -= 1

    assert "message template" in _rejected_fresh(snapshot, missing_template)

    # Saved wording is immutable: meeting version 1 again with
    # different words refuses, even under the update policy.
    document = copy.deepcopy(snapshot)
    row = next(
        r
        for r in document["message_template_versions"]
        if r["template_channel"] == "email" and r["version"] == 1
    )
    row["body"] = "Chamber {chamber} is at {temperature} C!"
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is False
    assert "immutable" in " ".join(error["error"] for error in summary["errors"])


def test_snapshot_ops15_job_guards(conn: sqlite3.Connection) -> None:
    seed_ops15(conn)
    snapshot = interchange.export_snapshot(conn)

    def counters_mismatch(document: dict) -> None:
        row = next(r for r in document["scheduled_jobs"] if r["name"] == "nightly backup")
        row["total_runs"] += 1
        row["total_failures"] += 1
        row["consecutive_failures"] += 1

    assert "disagree with the run ledger" in _rejected_fresh(snapshot, counters_mismatch)

    def appended_run(document: dict) -> None:
        extra = dict(document["scheduled_job_runs"][-1])
        extra["started_at"] = "2026-12-27T06:00:00Z"
        extra["finished_at"] = "2026-12-27T06:02:00Z"
        document["scheduled_job_runs"].append(extra)
        document["counts"]["scheduled_job_runs"] += 1

    assert "disagree with the run ledger" in _rejected_fresh(snapshot, appended_run)

    def duration_mismatch(document: dict) -> None:
        document["scheduled_job_runs"][0]["duration_seconds"] += 60

    assert "duration" in _rejected_fresh(snapshot, duration_mismatch)

    def overlapping_runs(document: dict) -> None:
        row = document["scheduled_job_runs"][1]
        row["started_at"] = "2026-12-24T06:04:00Z"
        row["finished_at"] = "2026-12-24T06:05:00Z"

    assert "overlap" in _rejected_fresh(snapshot, overlapping_runs)

    def missing_job(document: dict) -> None:
        document["scheduled_jobs"] = [
            r for r in document["scheduled_jobs"] if r["name"] != "nightly backup"
        ]
        document["counts"]["scheduled_jobs"] -= 1

    assert "scheduled job" in _rejected_fresh(snapshot, missing_job)

    def streak_mismatch(document: dict) -> None:
        row = next(r for r in document["scheduled_jobs"] if r["name"] == "nightly backup")
        row["consecutive_failures"] = 0

    assert "streak" in _rejected_fresh(snapshot, streak_mismatch)


def test_snapshot_ops15_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops15(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "scheduled_job_runs",
        "scheduled_jobs",
        "message_template_versions",
        "message_templates",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    for entity in ENTITIES:
        assert exported[entity] == []
    with pytest.raises(ValidationError, match="message_templates"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="message_templates"):
        transfer.export_csv(conn, "message_templates")


def test_ops15_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops15(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "message_template_incoherent" not in names
    assert "scheduled_job_incoherent" not in names
    assert "scheduled_job_overdue" not in names
    assert "scheduled_job_failing" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["message_templates_alerts"]["status"] == "ok"
    assert checks["scheduled_jobs_alerts"]["status"] == "ok"

    for entity in ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
    assert "excursion-alert" in transfer.export_csv(conn, "message_templates")
    assert "nightly backup" in transfer.export_csv(conn, "scheduled_jobs")

    # An enabled job overdue past its interval and failing
    # repeatedly needs attention.
    conn.execute(
        "UPDATE scheduled_jobs SET next_run_at = '2026-12-20T06:00:00Z', "
        "consecutive_failures = 3, total_failures = 3 WHERE name = 'nightly backup'"
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "scheduled_job_overdue" in names
    assert "scheduled_job_failing" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["scheduled_jobs_alerts"]["status"] == "degraded"
    assert checks["scheduled_jobs_alerts"]["overdue_jobs"] == 1
    assert checks["scheduled_jobs_alerts"]["failing_jobs"] == 1

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE message_templates SET current_version = 9
            WHERE channel = 'email';
        UPDATE scheduled_jobs SET total_runs = 99
            WHERE name = 'nightly backup';
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "message_template_incoherent" in names
    assert "scheduled_job_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["message_templates_alerts"]["status"] == "degraded"
