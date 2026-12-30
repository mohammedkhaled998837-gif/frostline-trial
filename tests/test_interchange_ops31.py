"""Snapshot v36 completeness: dock door access holds."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import dock, doorhold, interchange, observability, transfer
from frostline.errors import ValidationError
from frostline.timeutil import parse_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops31(conn: sqlite3.Connection) -> None:
    dock.create_door(conn, code="DOCK-1", kind="inbound")
    dock.create_door(conn, code="DOCK-2", kind="outbound")
    doorhold.place_hold(
        conn,
        "DOCK-1",
        "Leveller plate cracked",
        category="damage",
        severity="critical",
        note="Barrier across the pit",
        review_by="2027-01-15",
        actor="ops",
    )
    # A released hold and its replacement both restore.
    first = doorhold.place_hold(conn, "DOCK-2", "Seal torn at hinge", actor="ops")
    doorhold.release_hold(conn, first["id"], note="Seal replaced", actor="ops")
    doorhold.place_hold(conn, "DOCK-2", "Restraint sensor faulty", category="safety", actor="ops")


def test_snapshot_v36_round_trip_ops31(conn: sqlite3.Connection) -> None:
    seed_ops31(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["dock_door_holds"] == 3
    statuses = [row["status"] for row in snapshot["dock_door_holds"]]
    assert statuses.count("active") == 2
    assert statuses.count("released") == 1

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["dock_door_holds"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["dock_door_holds"] == snapshot["dock_door_holds"]
        assert doorhold.check_door_hold(fresh, "DOCK-1")["on_hold"] is True
        assert (
            doorhold.check_door_hold(fresh, "DOCK-2")["hold"]["reason"] == "Restraint sensor faulty"
        )

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["dock_door_holds"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["dock_door_holds"]["skipped"] == 3

        # A reworded active hold overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["dock_door_holds"]:
            if row["reason"] == "Restraint sensor faulty":
                row["reason"] = "Restraint sensor faulty, intermittent"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        reasons = {h["reason"] for h in doorhold.list_holds(fresh, door_code="DOCK-2")}
        assert "Restraint sensor faulty, intermittent" in reasons

        # The source releasing an active hold releases it here;
        # the older document cannot then resurrect it.
        released = copy.deepcopy(snapshot)
        for row in released["dock_door_holds"]:
            if row["reason"] == "Leveller plate cracked":
                created = parse_ts(row["created_at"])
                released_stamp = (created + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                row["status"] = "released"
                row["updated_at"] = released_stamp
                row["updated_by"] = "crew"
                row["released_at"] = released_stamp
                row["released_by"] = "crew"
                row["release_note"] = "Plate welded"
        summary = interchange.import_snapshot(fresh, released, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert doorhold.check_door_hold(fresh, "DOCK-1")["on_hold"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v35_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 35,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["dock_door_holds"]["created"] == 0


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
    rows = document["dock_door_holds"]
    return next(row for row in rows if row["reason"].startswith("Leveller"))


def test_snapshot_ops31_guards(conn: sqlite3.Connection) -> None:
    seed_ops31(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_door(document: dict) -> None:
        _active(document)["door_code"] = "dock-1"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_door)

    def unknown_door(document: dict) -> None:
        _active(document)["door_code"] = "GHOST"

    assert "not in the door register" in _rejected_fresh(snapshot, unknown_door)

    def padded_reason(document: dict) -> None:
        _active(document)["reason"] = " Leveller plate cracked "

    assert "not canonical" in _rejected_fresh(snapshot, padded_reason)

    def invisible_note(document: dict) -> None:
        _active(document)["note"] = "Barrier\u200b across the pit"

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
        row["reason"] = "Second hold, same door"
        document["dock_door_holds"].append(row)
        document["counts"]["dock_door_holds"] += 1

    assert "already has active access hold" in _rejected_fresh(snapshot, second_active)


def test_snapshot_ops31_release_guards(conn: sqlite3.Connection) -> None:
    seed_ops31(conn)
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
        row = next(r for r in document["dock_door_holds"] if r["status"] == "released")
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_note"] = ""

    assert "released_at disagrees" in _rejected_fresh(snapshot, released_without_release)

    def release_disagrees(document: dict) -> None:
        row = next(r for r in document["dock_door_holds"] if r["status"] == "released")
        row["released_at"] = "2027-01-01T00:00:00Z"

    assert "release stamps disagree" in _rejected_fresh(snapshot, release_disagrees)

    def lookalike_actor(document: dict) -> None:
        _active(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        _active(document)["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops31_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops31(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE dock_door_holds")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["dock_door_holds"] == []
    with pytest.raises(ValidationError, match="dock_door_holds"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="dock_door_holds"):
        transfer.export_csv(conn, "dock_door_holds")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_hold_incoherent" not in names
    assert "dock_door_hold_retired_door" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "dock_door_holds_alerts" not in checks


def test_ops31_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops31(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_hold_incoherent" not in names
    assert "dock_door_hold_retired_door" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["dock_door_holds_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "dock_door_holds")
    assert text.splitlines()[0].startswith("door_code,category,severity,reason,note,review_by")
    assert (
        "DOCK-1,damage,critical,Leveller plate cracked,"
        "Barrier across the pit,2027-01-15,active" in text
    )
    assert len(text.splitlines()) == 4

    # An active hold left on a retired door needs attention.
    dock.set_door_status(conn, "DOCK-1", status="retired")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_hold_retired_door" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["dock_door_holds_alerts"]["status"] == "degraded"
    assert checks["dock_door_holds_alerts"]["retired_door_holds"] == 1

    # Corrupt the data the way hand edits could: a padded reason,
    # a second active hold, and one for a door that is gone.
    conn.executescript(
        """
        UPDATE dock_door_holds
        SET reason = ' Leveller plate cracked '
        WHERE reason = 'Leveller plate cracked';
        DROP INDEX idx_dock_door_holds_active_identity;
        INSERT INTO dock_door_holds (door_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('DOCK-2', 'safety', 'major', 'Second active hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        INSERT INTO dock_door_holds (door_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('GHOST', 'safety', 'major', 'Ghost door hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_hold_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded reason, the two-active pair, and the ghost door.
    assert checks["dock_door_holds_alerts"]["incoherent_holds"] == 3
