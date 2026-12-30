"""Snapshot v35 completeness: chamber access holds."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import backup as backup_module
from frostline import chamberhold, chambers, interchange, observability, transfer
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.timeutil import parse_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _chamber(conn: sqlite3.Connection, code: str) -> None:
    chambers.create_chamber(
        conn,
        code=code,
        name=f"Chamber {code}",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )


def seed_ops30(conn: sqlite3.Connection) -> None:
    _chamber(conn, "FZ-01")
    _chamber(conn, "FZ-02")
    chamberhold.place_hold(
        conn,
        "FZ-01",
        "Refrigerant leak at evaporator",
        category="safety",
        severity="critical",
        note="Ventilate before entry",
        review_by="2027-01-15",
        actor="ops",
    )
    # A released hold and its replacement both restore.
    first = chamberhold.place_hold(conn, "FZ-02", "Door seal torn", actor="ops")
    chamberhold.release_hold(conn, first["id"], note="Seal replaced", actor="ops")
    chamberhold.place_hold(
        conn, "FZ-02", "Calibration overdue", category="calibration", actor="ops"
    )


def test_snapshot_v35_round_trip_ops30(conn: sqlite3.Connection) -> None:
    seed_ops30(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["chamber_access_holds"] == 3
    statuses = [row["status"] for row in snapshot["chamber_access_holds"]]
    assert statuses.count("active") == 2
    assert statuses.count("released") == 1

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["chamber_access_holds"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["chamber_access_holds"] == snapshot["chamber_access_holds"]
        assert chamberhold.check_chamber_hold(fresh, "FZ-01")["on_hold"] is True
        assert (
            chamberhold.check_chamber_hold(fresh, "FZ-02")["hold"]["reason"]
            == "Calibration overdue"
        )

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["chamber_access_holds"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["chamber_access_holds"]["skipped"] == 3

        # A reworded active hold overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["chamber_access_holds"]:
            if row["reason"] == "Calibration overdue":
                row["reason"] = "Calibration overdue, probe drift"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        reasons = {h["reason"] for h in chamberhold.list_holds(fresh, chamber_code="FZ-02")}
        assert "Calibration overdue, probe drift" in reasons

        # The source releasing an active hold releases it here;
        # the older document cannot then resurrect it.
        released = copy.deepcopy(snapshot)
        for row in released["chamber_access_holds"]:
            if row["reason"] == "Refrigerant leak at evaporator":
                created = parse_ts(row["created_at"])
                released_stamp = (created + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                row["status"] = "released"
                row["updated_at"] = released_stamp
                row["updated_by"] = "crew"
                row["released_at"] = released_stamp
                row["released_by"] = "crew"
                row["release_note"] = "Leak repaired"
        summary = interchange.import_snapshot(fresh, released, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert chamberhold.check_chamber_hold(fresh, "FZ-01")["on_hold"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v34_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 34,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["chamber_access_holds"]["created"] == 0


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
    rows = document["chamber_access_holds"]
    return next(row for row in rows if row["reason"].startswith("Refrigerant"))


def test_snapshot_ops30_guards(conn: sqlite3.Connection) -> None:
    seed_ops30(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_chamber(document: dict) -> None:
        _active(document)["chamber_code"] = "fz-01"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_chamber)

    def unknown_chamber(document: dict) -> None:
        _active(document)["chamber_code"] = "GHOST"

    assert "not in the chamber register" in _rejected_fresh(snapshot, unknown_chamber)

    def padded_reason(document: dict) -> None:
        _active(document)["reason"] = " Refrigerant leak at evaporator "

    assert "not canonical" in _rejected_fresh(snapshot, padded_reason)

    def invisible_note(document: dict) -> None:
        _active(document)["note"] = "Ventilate\u200b before entry"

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
        row["reason"] = "Second hold, same chamber"
        document["chamber_access_holds"].append(row)
        document["counts"]["chamber_access_holds"] += 1

    assert "already has active access hold" in _rejected_fresh(snapshot, second_active)


def test_snapshot_ops30_release_guards(conn: sqlite3.Connection) -> None:
    seed_ops30(conn)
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
        row = next(r for r in document["chamber_access_holds"] if r["status"] == "released")
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_note"] = ""

    assert "released_at disagrees" in _rejected_fresh(snapshot, released_without_release)

    def release_disagrees(document: dict) -> None:
        row = next(r for r in document["chamber_access_holds"] if r["status"] == "released")
        row["released_at"] = "2027-01-01T00:00:00Z"

    assert "release stamps disagree" in _rejected_fresh(snapshot, release_disagrees)

    def lookalike_actor(document: dict) -> None:
        _active(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        _active(document)["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops30_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops30(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE chamber_access_holds")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["chamber_access_holds"] == []
    with pytest.raises(ValidationError, match="chamber_access_holds"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="chamber_access_holds"):
        transfer.export_csv(conn, "chamber_access_holds")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_access_hold_incoherent" not in names
    assert "chamber_access_hold_decommissioned_chamber" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "chamber_access_holds_alerts" not in checks


def test_ops30_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops30(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_access_hold_incoherent" not in names
    assert "chamber_access_hold_decommissioned_chamber" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["chamber_access_holds_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "chamber_access_holds")
    assert text.splitlines()[0].startswith("chamber_code,category,severity,reason,note,review_by")
    assert (
        "FZ-01,safety,critical,Refrigerant leak at evaporator,"
        "Ventilate before entry,2027-01-15,active" in text
    )
    assert len(text.splitlines()) == 4

    # An active hold left on a decommissioned chamber needs attention.
    chambers.update_chamber(conn, "FZ-01", status="decommissioned")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_access_hold_decommissioned_chamber" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["chamber_access_holds_alerts"]["status"] == "degraded"
    assert checks["chamber_access_holds_alerts"]["decommissioned_chamber_holds"] == 1

    # Corrupt the data the way hand edits could: a padded reason,
    # a second active hold, and one for a chamber that is gone.
    conn.executescript(
        """
        UPDATE chamber_access_holds
        SET reason = ' Refrigerant leak at evaporator '
        WHERE reason = 'Refrigerant leak at evaporator';
        DROP INDEX idx_chamber_access_holds_active_identity;
        INSERT INTO chamber_access_holds (chamber_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('FZ-02', 'safety', 'major', 'Second active hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        INSERT INTO chamber_access_holds (chamber_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('GHOST', 'safety', 'major', 'Ghost chamber hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_access_hold_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded reason, the two-active pair, and the ghost chamber.
    assert checks["chamber_access_holds_alerts"]["incoherent_holds"] == 3
