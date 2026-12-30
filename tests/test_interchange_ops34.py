"""Snapshot v39 completeness: location holds."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, locationhold, locations, observability, transfer
from frostline.errors import ValidationError
from frostline.timeutil import parse_ts
from helpers import seed_chamber

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops34(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-3")
    locationhold.place_hold(
        conn,
        "A-01-2",
        "Rack upright bent after forklift strike",
        category="structural",
        severity="critical",
        note="Bay taped off",
        review_by="2027-01-15",
        actor="ops",
    )
    # A released hold and its replacement both restore.
    first = locationhold.place_hold(conn, "A-01-3", "Sprinkler head weeping", actor="ops")
    locationhold.release_hold(conn, first["id"], note="Head replaced", actor="ops")
    locationhold.place_hold(
        conn, "A-01-3", "Floor drain backing up", category="contamination", actor="ops"
    )


def test_snapshot_v39_round_trip_ops34(conn: sqlite3.Connection) -> None:
    seed_ops34(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["location_holds"] == 3
    statuses = [row["status"] for row in snapshot["location_holds"]]
    assert statuses.count("active") == 2
    assert statuses.count("released") == 1

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["location_holds"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["location_holds"] == snapshot["location_holds"]
        assert locationhold.check_location_hold(fresh, "A-01-2")["on_hold"] is True
        assert (
            locationhold.check_location_hold(fresh, "A-01-3")["hold"]["reason"]
            == "Floor drain backing up"
        )

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["location_holds"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["location_holds"]["skipped"] == 3

        # A reworded active hold overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["location_holds"]:
            if row["reason"] == "Floor drain backing up":
                row["reason"] = "Floor drain backing up again"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        reasons = {h["reason"] for h in locationhold.list_holds(fresh, location_code="A-01-3")}
        assert "Floor drain backing up again" in reasons

        # The source releasing an active hold releases it here;
        # the older document cannot then resurrect it.
        released = copy.deepcopy(snapshot)
        for row in released["location_holds"]:
            if row["reason"] == "Rack upright bent after forklift strike":
                created = parse_ts(row["created_at"])
                released_stamp = (created + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                row["status"] = "released"
                row["updated_at"] = released_stamp
                row["updated_by"] = "crew"
                row["released_at"] = released_stamp
                row["released_by"] = "crew"
                row["release_note"] = "Upright replaced and inspected"
        summary = interchange.import_snapshot(fresh, released, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert locationhold.check_location_hold(fresh, "A-01-2")["on_hold"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v38_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 38,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["location_holds"]["created"] == 0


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
    rows = document["location_holds"]
    return next(row for row in rows if row["reason"].startswith("Rack upright"))


def test_snapshot_ops34_guards(conn: sqlite3.Connection) -> None:
    seed_ops34(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_location(document: dict) -> None:
        _active(document)["location_code"] = "a-01-2"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_location)

    def unknown_location(document: dict) -> None:
        _active(document)["location_code"] = "Z-99-9"

    assert "not in the location register" in _rejected_fresh(snapshot, unknown_location)

    def padded_reason(document: dict) -> None:
        _active(document)["reason"] = " Rack upright bent after forklift strike "

    assert "not canonical" in _rejected_fresh(snapshot, padded_reason)

    def invisible_note(document: dict) -> None:
        _active(document)["note"] = "Bay\u200b taped off"

    assert _rejected_fresh(snapshot, invisible_note)

    def bogus_category(document: dict) -> None:
        _active(document)["category"] = "cosmetic"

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
        row["reason"] = "Second hold, same location"
        document["location_holds"].append(row)
        document["counts"]["location_holds"] += 1

    assert "already has active" in _rejected_fresh(snapshot, second_active)


def test_snapshot_ops34_release_guards(conn: sqlite3.Connection) -> None:
    seed_ops34(conn)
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
        row = next(r for r in document["location_holds"] if r["status"] == "released")
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_note"] = ""

    assert "released_at disagrees" in _rejected_fresh(snapshot, released_without_release)

    def release_disagrees(document: dict) -> None:
        row = next(r for r in document["location_holds"] if r["status"] == "released")
        row["released_at"] = "2027-01-01T00:00:00Z"

    assert "release stamps disagree" in _rejected_fresh(snapshot, release_disagrees)

    def lookalike_actor(document: dict) -> None:
        _active(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        _active(document)["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops34_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops34(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE location_holds")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["location_holds"] == []
    with pytest.raises(ValidationError, match="location_holds"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="location_holds"):
        transfer.export_csv(conn, "location_holds")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "location_hold_incoherent" not in names
    assert "location_hold_decommissioned_location" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "location_holds_alerts" not in checks


def test_ops34_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops34(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "location_hold_incoherent" not in names
    assert "location_hold_decommissioned_location" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["location_holds_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "location_holds")
    assert text.splitlines()[0].startswith("location_code,category,severity,reason,note,review_by")
    assert (
        "A-01-2,structural,critical,Rack upright bent after forklift strike,"
        "Bay taped off,2027-01-15,active" in text
    )
    assert len(text.splitlines()) == 4

    # An active hold left on a decommissioned location needs attention.
    locations.update_location(conn, "A-01-2", status="decommissioned")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "location_hold_decommissioned_location" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["location_holds_alerts"]["status"] == "degraded"
    assert checks["location_holds_alerts"]["decommissioned_location_holds"] == 1

    # Corrupt the data the way hand edits could: a padded reason,
    # a second active hold, and one for a location that is gone.
    conn.executescript(
        """
        UPDATE location_holds
        SET reason = ' Rack upright bent after forklift strike '
        WHERE reason = 'Rack upright bent after forklift strike';
        DROP INDEX idx_location_holds_active_identity;
        INSERT INTO location_holds (location_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('A-01-3', 'contamination', 'major', 'Second active hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        INSERT INTO location_holds (location_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('Z-99-9', 'contamination', 'major', 'Ghost location hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "location_hold_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded reason, the two-active pair, and the ghost location.
    assert checks["location_holds_alerts"]["incoherent_holds"] == 3
