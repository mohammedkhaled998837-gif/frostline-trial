"""Snapshot v37 completeness: sensor holds."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from chambers_helpers import make_chamber, make_sensor
from frostline import backup as backup_module
from frostline import chambers, interchange, observability, sensorhold, transfer
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.timeutil import parse_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops32(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn, "FZ-01-S1")
    make_sensor(conn, "FZ-01-S2")
    sensorhold.place_hold(
        conn,
        "FZ-01-S1",
        "Drifting 2 degrees high",
        category="drift",
        severity="critical",
        note="Against pair sensor",
        review_by="2027-01-15",
        actor="ops",
    )
    # A released hold and its replacement both restore.
    first = sensorhold.place_hold(conn, "FZ-01-S2", "Cable chafed at gland", actor="ops")
    sensorhold.release_hold(conn, first["id"], note="Cable replaced", actor="ops")
    sensorhold.place_hold(
        conn, "FZ-01-S2", "Reading frozen at setpoint", category="communication", actor="ops"
    )


def test_snapshot_v37_round_trip_ops32(conn: sqlite3.Connection) -> None:
    seed_ops32(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["sensor_holds"] == 3
    statuses = [row["status"] for row in snapshot["sensor_holds"]]
    assert statuses.count("active") == 2
    assert statuses.count("released") == 1

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["sensor_holds"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["sensor_holds"] == snapshot["sensor_holds"]
        assert sensorhold.check_sensor_hold(fresh, "FZ-01-S1")["on_hold"] is True
        assert (
            sensorhold.check_sensor_hold(fresh, "FZ-01-S2")["hold"]["reason"]
            == "Reading frozen at setpoint"
        )

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["sensor_holds"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["sensor_holds"]["skipped"] == 3

        # A reworded active hold overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["sensor_holds"]:
            if row["reason"] == "Reading frozen at setpoint":
                row["reason"] = "Reading frozen at setpoint, intermittent"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        reasons = {h["reason"] for h in sensorhold.list_holds(fresh, sensor_code="FZ-01-S2")}
        assert "Reading frozen at setpoint, intermittent" in reasons

        # The source releasing an active hold releases it here;
        # the older document cannot then resurrect it.
        released = copy.deepcopy(snapshot)
        for row in released["sensor_holds"]:
            if row["reason"] == "Drifting 2 degrees high":
                created = parse_ts(row["created_at"])
                released_stamp = (created + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                row["status"] = "released"
                row["updated_at"] = released_stamp
                row["updated_by"] = "crew"
                row["released_at"] = released_stamp
                row["released_by"] = "crew"
                row["release_note"] = "Recalibrated against reference"
        summary = interchange.import_snapshot(fresh, released, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert sensorhold.check_sensor_hold(fresh, "FZ-01-S1")["on_hold"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v36_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 36,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["sensor_holds"]["created"] == 0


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


def _active(document: dict) -> dict:
    rows = document["sensor_holds"]
    return next(row for row in rows if row["reason"].startswith("Drifting"))


def test_snapshot_ops32_guards(conn: sqlite3.Connection) -> None:
    seed_ops32(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_sensor(document: dict) -> None:
        _active(document)["sensor_code"] = "fz-01-s1"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_sensor)

    def unknown_sensor(document: dict) -> None:
        _active(document)["sensor_code"] = "GHOST"

    assert "not in the sensor register" in _rejected_fresh(snapshot, unknown_sensor)

    def padded_reason(document: dict) -> None:
        _active(document)["reason"] = " Drifting 2 degrees high "

    assert "not canonical" in _rejected_fresh(snapshot, padded_reason)

    def invisible_note(document: dict) -> None:
        _active(document)["note"] = "Against\u200b pair sensor"

    assert _rejected_fresh(snapshot, invisible_note)

    def bogus_category(document: dict) -> None:
        _active(document)["category"] = "fraud"

    assert _rejected_fresh(snapshot, bogus_category)

    def bogus_severity(document: dict) -> None:
        _active(document)["severity"] = "fatal"

    assert _rejected_fresh(snapshot, bogus_severity)

    def impossible_review_date(document: dict) -> None:
        _active(document)["review_by"] = "2027-02-30"

    assert _rejected_fresh(snapshot, impossible_review_date)

    def second_active(document: dict) -> None:
        row = copy.deepcopy(_active(document))
        row["created_at"] = "2026-12-27T00:00:00Z"
        row["updated_at"] = "2026-12-27T00:00:00Z"
        row["reason"] = "Second hold, same sensor"
        document["sensor_holds"].append(row)
        document["counts"]["sensor_holds"] += 1

    assert "already has active hold" in _rejected_fresh(snapshot, second_active)


def test_snapshot_ops32_release_guards(conn: sqlite3.Connection) -> None:
    seed_ops32(conn)
    snapshot = interchange.export_snapshot(conn)

    def bogus_status(document: dict) -> None:
        _active(document)["status"] = "pending"

    assert _rejected_fresh(snapshot, bogus_status)

    def active_with_release(document: dict) -> None:
        row = _active(document)
        row["released_at"] = row["updated_at"]
        row["released_by"] = row["updated_by"]

    assert "released_at disagrees" in _rejected_fresh(snapshot, active_with_release)

    def released_without_release(document: dict) -> None:
        row = next(r for r in document["sensor_holds"] if r["status"] == "released")
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_note"] = ""

    assert "released_at disagrees" in _rejected_fresh(snapshot, released_without_release)

    def release_disagrees(document: dict) -> None:
        row = next(r for r in document["sensor_holds"] if r["status"] == "released")
        row["released_at"] = "2027-01-01T00:00:00Z"

    assert "release stamps disagree" in _rejected_fresh(snapshot, release_disagrees)

    def lookalike_actor(document: dict) -> None:
        _active(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        _active(document)["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops32_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops32(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE sensor_holds")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["sensor_holds"] == []
    with pytest.raises(ValidationError, match="sensor_holds"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="sensor_holds"):
        transfer.export_csv(conn, "sensor_holds")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "sensor_hold_incoherent" not in names
    assert "sensor_hold_retired_sensor" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "sensor_holds_alerts" not in checks


def test_ops32_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops32(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "sensor_hold_incoherent" not in names
    assert "sensor_hold_retired_sensor" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["sensor_holds_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "sensor_holds")
    assert text.splitlines()[0].startswith("sensor_code,category,severity,reason,note,review_by")
    assert (
        "FZ-01-S1,drift,critical,Drifting 2 degrees high,"
        "Against pair sensor,2027-01-15,active" in text
    )
    assert len(text.splitlines()) == 4

    # An active hold left on a retired sensor needs attention.
    chambers.set_sensor_status(conn, "FZ-01-S1", status="retired")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "sensor_hold_retired_sensor" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["sensor_holds_alerts"]["status"] == "degraded"
    assert checks["sensor_holds_alerts"]["retired_sensor_holds"] == 1

    # Corrupt the data the way hand edits could: a padded reason,
    # a second active hold, and one for a sensor that is gone.
    conn.executescript(
        """
        UPDATE sensor_holds
        SET reason = ' Drifting 2 degrees high '
        WHERE reason = 'Drifting 2 degrees high';
        DROP INDEX idx_sensor_holds_active_identity;
        INSERT INTO sensor_holds (sensor_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('FZ-01-S2', 'drift', 'major', 'Second active hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        INSERT INTO sensor_holds (sensor_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('GHOST', 'drift', 'major', 'Ghost sensor hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "sensor_hold_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded reason, the two-active pair, and the ghost sensor.
    assert checks["sensor_holds_alerts"]["incoherent_holds"] == 3
