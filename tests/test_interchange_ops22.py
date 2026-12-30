"""Snapshot v27 completeness: dock door blackout windows."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import blackout, dock, interchange, observability, sites, transfer
from frostline import db as db_module
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops22(conn: sqlite3.Connection) -> None:
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="inbound", site_code="MAIN")
    dock.create_door(conn, code="DOCK-2", kind="both", site_code="MAIN")
    first = blackout.create_blackout(
        conn,
        "DOCK-1",
        "2026-12-28T06:00:00Z",
        "2026-12-28T18:00:00Z",
        "Seal replacement",
        actor="ops",
    )
    blackout.cancel_blackout(conn, first["id"], actor="ops")
    # The freed slot is recorded again; both rows are history.
    blackout.create_blackout(
        conn,
        "DOCK-1",
        "2026-12-28T06:00:00Z",
        "2026-12-28T18:00:00Z",
        "Seal replacement, rescheduled crew",
        actor="ops",
    )
    blackout.create_blackout(
        conn,
        "DOCK-2",
        "2026-12-29T22:00:00Z",
        "2026-12-30T06:00:00Z",
        "Leveller repair",
        actor="ops",
    )


def test_snapshot_v27_round_trip_ops22(conn: sqlite3.Connection) -> None:
    seed_ops22(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["dock_door_blackouts"] == 3
    assert snapshot["dock_door_blackouts"][0]["door_code"] == "DOCK-1"

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["dock_door_blackouts"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["dock_door_blackouts"] == snapshot["dock_door_blackouts"]
        # The active window blocks its door; the cancelled twin
        # beside it does not resurrect or double-block.
        check = blackout.check_blackout(fresh, "DOCK-1", at="2026-12-28T12:00:00Z")
        assert check["blacked_out"] is True
        assert len(check["blackouts"]) == 1
        assert check["blackouts"][0]["reason"] == "Seal replacement, rescheduled crew"

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["dock_door_blackouts"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["dock_door_blackouts"]["skipped"] == 3

        # A reworded active window overwrites under update; the
        # cancelled history beside it is left exactly as recorded.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["dock_door_blackouts"]:
            if row["status"] == "active" and row["door_code"] == "DOCK-1":
                row["reason"] = "Seal replacement, night crew"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        check = blackout.check_blackout(fresh, "DOCK-1", at="2026-12-28T12:00:00Z")
        assert check["blackouts"][0]["reason"] == "Seal replacement, night crew"

        # Rewriting the cancelled row is refused, even under update.
        rewritten = copy.deepcopy(snapshot)
        for row in rewritten["dock_door_blackouts"]:
            if row["status"] == "cancelled":
                row["reason"] = "Seal replacement, rewritten"
        summary = interchange.import_snapshot(fresh, rewritten, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v26_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 26,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["dock_door_blackouts"]["created"] == 0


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


def test_snapshot_ops22_guards(conn: sqlite3.Connection) -> None:
    seed_ops22(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_door(document: dict) -> None:
        document["dock_door_blackouts"][0]["door_code"] = "dock-1"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_door)

    def unknown_door(document: dict) -> None:
        document["dock_door_blackouts"][0]["door_code"] = "DOCK-9"

    assert "not in the door register" in _rejected_fresh(snapshot, unknown_door)

    def padded_reason(document: dict) -> None:
        document["dock_door_blackouts"][0]["reason"] = "Seal  replacement"

    assert "not canonical" in _rejected_fresh(snapshot, padded_reason)

    def lookalike_actor(document: dict) -> None:
        document["dock_door_blackouts"][0]["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def offset_window(document: dict) -> None:
        document["dock_door_blackouts"][0]["starts_at"] = "2026-12-28T08:00:00+02:00"

    assert "not canonical" in _rejected_fresh(snapshot, offset_window)

    def reversed_window(document: dict) -> None:
        row = document["dock_door_blackouts"][0]
        row["starts_at"], row["ends_at"] = row["ends_at"], row["starts_at"]

    assert _rejected_fresh(snapshot, reversed_window)

    def cancelled_without_stamp(document: dict) -> None:
        for row in document["dock_door_blackouts"]:
            if row["status"] == "cancelled":
                row["cancelled_at"] = ""
                row["cancelled_by"] = ""

    assert "cancelled_at disagrees" in _rejected_fresh(snapshot, cancelled_without_stamp)

    def overlapping_active(document: dict) -> None:
        clash = copy.deepcopy(document["dock_door_blackouts"][2])
        clash["door_code"] = "DOCK-1"
        clash["starts_at"] = "2026-12-28T12:00:00Z"
        clash["ends_at"] = "2026-12-28T20:00:00Z"
        document["dock_door_blackouts"].append(clash)
        document["counts"]["dock_door_blackouts"] = 4

    assert "already blacked out" in _rejected_fresh(snapshot, overlapping_active)

    def updated_before_created(document: dict) -> None:
        document["dock_door_blackouts"][0]["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops22_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops22(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE dock_door_blackouts")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["dock_door_blackouts"] == []
    with pytest.raises(ValidationError, match="dock_door_blackouts"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="dock_door_blackouts"):
        transfer.export_csv(conn, "dock_door_blackouts")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_blackout_incoherent" not in names
    assert "dock_door_blackout_stale" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "dock_door_blackouts_alerts" not in checks


def test_ops22_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops22(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_blackout_incoherent" not in names
    assert "dock_door_blackout_stale" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["dock_door_blackouts_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "dock_door_blackouts")
    assert text.splitlines()[0].startswith("door_code,starts_at,ends_at,reason")
    assert "DOCK-1,2026-12-28T06:00:00Z" in text
    assert len(text.splitlines()) == 4

    # An active window that ended over a year ago needs attention.
    blackout.create_blackout(
        conn,
        "DOCK-2",
        "2025-01-05T06:00:00Z",
        "2025-01-05T18:00:00Z",
        "Old yard closure",
        actor="ops",
    )
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_blackout_stale" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["dock_door_blackouts_alerts"]["status"] == "degraded"
    assert checks["dock_door_blackouts_alerts"]["stale_blackouts"] == 1

    # Corrupt the data the way hand edits could: a double-spaced
    # reason, an overlapping active window, and a blackout whose
    # door does not exist.
    conn.executescript(
        """
        UPDATE dock_door_blackouts SET reason = 'Seal  replacement'
        WHERE status = 'cancelled';
        INSERT INTO dock_door_blackouts (door_code, starts_at, ends_at,
            reason, status, created_at, created_by, updated_at, updated_by)
        VALUES ('DOCK-1', '2026-12-28T12:00:00Z', '2026-12-28T20:00:00Z',
            'Overlapping works', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops');
        INSERT INTO dock_door_blackouts (door_code, starts_at, ends_at,
            reason, status, created_at, created_by, updated_at, updated_by)
        VALUES ('DOCK-9', '2027-01-05T06:00:00Z', '2027-01-05T18:00:00Z',
            'Ghost door works', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_blackout_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["dock_door_blackouts_alerts"]["incoherent_blackouts"] == 3
