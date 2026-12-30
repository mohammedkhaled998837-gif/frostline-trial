"""Snapshot v43 completeness: container holds."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import backup as backup_module
from frostline import containerhold, interchange, observability, transfer, yard
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.timeutil import parse_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops38(conn: sqlite3.Connection) -> None:
    yard.create_vehicle(conn, plate="MSKU-204", kind="container")
    yard.create_vehicle(
        conn, plate="REEF-77", kind="reefer_container", reefer_setpoint_milli=-18000
    )
    yard.create_vehicle(conn, plate="TRL-9", kind="trailer")
    containerhold.place_hold(
        conn,
        "MSKU-204",
        "Door seal torn at the hinge",
        category="damage",
        severity="critical",
        note="Customs bay 2",
        review_by="2027-01-15",
        actor="ops",
    )
    # A released hold and its replacement both restore.
    first = containerhold.place_hold(conn, "REEF-77", "Temperature excursion review", actor="ops")
    containerhold.release_hold(conn, first["id"], note="Cargo cleared", actor="ops")
    containerhold.place_hold(
        conn, "REEF-77", "Customs examination booked", category="customs", actor="ops"
    )


def test_snapshot_v43_round_trip_ops38(conn: sqlite3.Connection) -> None:
    seed_ops38(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["container_holds"] == 3
    statuses = [row["status"] for row in snapshot["container_holds"]]
    assert statuses.count("active") == 2
    assert statuses.count("released") == 1

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["container_holds"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["container_holds"] == snapshot["container_holds"]
        assert containerhold.check_container_hold(fresh, "MSKU-204")["on_hold"] is True
        assert (
            containerhold.check_container_hold(fresh, "REEF-77")["hold"]["reason"]
            == "Customs examination booked"
        )

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["container_holds"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["container_holds"]["skipped"] == 3

        # A reworded active hold overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["container_holds"]:
            if row["reason"] == "Customs examination booked":
                row["reason"] = "Customs examination booked for Monday"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        reasons = {h["reason"] for h in containerhold.list_holds(fresh, container_plate="REEF-77")}
        assert "Customs examination booked for Monday" in reasons

        # The source releasing an active hold releases it here;
        # the older document cannot then resurrect it.
        released = copy.deepcopy(snapshot)
        for row in released["container_holds"]:
            if row["reason"] == "Door seal torn at the hinge":
                created = parse_ts(row["created_at"])
                released_stamp = (created + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                row["status"] = "released"
                row["updated_at"] = released_stamp
                row["updated_by"] = "crew"
                row["released_at"] = released_stamp
                row["released_by"] = "crew"
                row["release_note"] = "Seal replaced and leak tested"
        summary = interchange.import_snapshot(fresh, released, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert containerhold.check_container_hold(fresh, "MSKU-204")["on_hold"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v42_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 42,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["container_holds"]["created"] == 0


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
    rows = document["container_holds"]
    return next(row for row in rows if row["reason"].startswith("Door seal"))


def test_snapshot_ops38_guards(conn: sqlite3.Connection) -> None:
    seed_ops38(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_plate(document: dict) -> None:
        _active(document)["container_plate"] = "msku-204"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_plate)

    def unknown_container(document: dict) -> None:
        _active(document)["container_plate"] = "GHOST-9"

    assert "not in the yard register" in _rejected_fresh(snapshot, unknown_container)

    def trailer_plate(document: dict) -> None:
        _active(document)["container_plate"] = "TRL-9"

    assert "not a container" in _rejected_fresh(snapshot, trailer_plate)

    def padded_reason(document: dict) -> None:
        _active(document)["reason"] = " Door seal torn at the hinge "

    assert "not canonical" in _rejected_fresh(snapshot, padded_reason)

    def invisible_note(document: dict) -> None:
        _active(document)["note"] = "Customs\u200b bay 2"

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
        row["reason"] = "Second hold, same box"
        document["container_holds"].append(row)
        document["counts"]["container_holds"] += 1

    assert "already has active" in _rejected_fresh(snapshot, second_active)


def test_snapshot_ops38_release_guards(conn: sqlite3.Connection) -> None:
    seed_ops38(conn)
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
        row = next(r for r in document["container_holds"] if r["status"] == "released")
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_note"] = ""

    assert "released_at disagrees" in _rejected_fresh(snapshot, released_without_release)

    def release_disagrees(document: dict) -> None:
        row = next(r for r in document["container_holds"] if r["status"] == "released")
        row["released_at"] = "2027-01-01T00:00:00Z"

    assert "release stamps disagree" in _rejected_fresh(snapshot, release_disagrees)

    def lookalike_actor(document: dict) -> None:
        _active(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        _active(document)["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops38_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops38(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE container_holds")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["container_holds"] == []
    with pytest.raises(ValidationError, match="container_holds"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="container_holds"):
        transfer.export_csv(conn, "container_holds")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "container_hold_incoherent" not in names
    assert "container_hold_retired_container" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "container_holds_alerts" not in checks


def test_ops38_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops38(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "container_hold_incoherent" not in names
    assert "container_hold_retired_container" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["container_holds_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "container_holds")
    header = "container_plate,category,severity,reason,note,review_by"
    assert text.splitlines()[0].startswith(header)
    assert (
        "MSKU-204,damage,critical,Door seal torn at the hinge,"
        "Customs bay 2,2027-01-15,active" in text
    )
    assert len(text.splitlines()) == 4

    # An active hold left on a retired container needs attention.
    yard.set_vehicle_status(conn, "MSKU-204", status="retired")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "container_hold_retired_container" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["container_holds_alerts"]["status"] == "degraded"
    assert checks["container_holds_alerts"]["retired_container_holds"] == 1

    # Corrupt the data the way hand edits could: a padded reason,
    # a second active hold, and one for a box that is gone.
    conn.executescript(
        """
        UPDATE container_holds
        SET reason = ' Door seal torn at the hinge '
        WHERE reason = 'Door seal torn at the hinge';
        DROP INDEX idx_container_holds_active_identity;
        INSERT INTO container_holds (container_plate, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('REEF-77', 'customs', 'major', 'Second active hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        INSERT INTO container_holds (container_plate, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('GHOST-9', 'customs', 'major', 'Ghost container hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "container_hold_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded reason, the two-active pair, and the ghost container.
    assert checks["container_holds_alerts"]["incoherent_holds"] == 3
