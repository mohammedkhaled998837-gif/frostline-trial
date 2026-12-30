"""Snapshot v31 completeness: dock door maintenance windows."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import dock, doormaint, interchange, observability, sites, transfer
from frostline.errors import ValidationError
from frostline.timeutil import parse_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops26(conn: sqlite3.Connection) -> None:
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="inbound", site_code="MAIN")
    dock.create_door(conn, code="DOCK-2", kind="both", site_code="MAIN")
    doormaint.create_window(
        conn,
        "DOCK-1",
        "2026-12-28T06:00:00Z",
        "2026-12-28T18:00:00Z",
        "Leveller overhaul",
        contractor="Doorworks Ltd",
        work_order="WO-1042",
        actor="ops",
    )
    done = doormaint.create_window(
        conn,
        "DOCK-1",
        "2026-12-20T06:00:00Z",
        "2026-12-20T18:00:00Z",
        "Door curtain refit",
        actor="ops",
    )
    doormaint.complete_window(conn, done["id"], actor="ops")
    # A cancelled window and its re-planned replacement both restore.
    called_off = doormaint.create_window(
        conn,
        "DOCK-2",
        "2026-12-29T06:00:00Z",
        "2026-12-29T12:00:00Z",
        "Sensor swap",
        actor="ops",
    )
    doormaint.cancel_window(conn, called_off["id"], actor="ops")
    doormaint.create_window(
        conn,
        "DOCK-2",
        "2026-12-29T06:00:00Z",
        "2026-12-29T12:00:00Z",
        "Sensor swap, second crew",
        actor="ops",
    )


def _closed_leveller_document(snapshot: dict) -> dict:
    """The snapshot with the scheduled leveller window completed at source."""
    closed = copy.deepcopy(snapshot)
    for row in closed["dock_door_maintenance_windows"]:
        if row["work"] == "Leveller overhaul":
            created = parse_ts(row["created_at"])
            closed_stamp = (created + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            row["status"] = "completed"
            row["updated_at"] = closed_stamp
            row["updated_by"] = "crew"
            row["closed_at"] = closed_stamp
            row["closed_by"] = "crew"
    return closed


def test_snapshot_v31_round_trip_ops26(conn: sqlite3.Connection) -> None:
    seed_ops26(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["dock_door_maintenance_windows"] == 4
    statuses = [row["status"] for row in snapshot["dock_door_maintenance_windows"]]
    assert statuses.count("scheduled") == 2
    assert statuses.count("completed") == 1
    assert statuses.count("cancelled") == 1

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["dock_door_maintenance_windows"]["created"] == 4

        restored = interchange.export_snapshot(fresh)
        assert (
            restored["dock_door_maintenance_windows"] == snapshot["dock_door_maintenance_windows"]
        )
        check = doormaint.check_maintenance(fresh, "DOCK-1", "2026-12-28T07:00:00Z")
        assert check["under_maintenance"] is True
        check = doormaint.check_maintenance(fresh, "DOCK-1", "2026-12-20T07:00:00Z")
        assert check["under_maintenance"] is False

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["dock_door_maintenance_windows"]["updated"] == 4

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["dock_door_maintenance_windows"]["skipped"] == 4

        # A reworded scheduled window overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["dock_door_maintenance_windows"]:
            if row["work"] == "Sensor swap, second crew":
                row["work"] = "Sensor swap, third crew"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        works = {w["work"] for w in doormaint.list_windows(fresh, door_code="DOCK-2")}
        assert "Sensor swap, third crew" in works

        # The source completing a scheduled window closes it here;
        # the older document cannot then resurrect it.
        closed = _closed_leveller_document(snapshot)
        summary = interchange.import_snapshot(fresh, closed, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        check = doormaint.check_maintenance(fresh, "DOCK-1", "2026-12-28T16:00:00Z")
        assert check["under_maintenance"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v30_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 30,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["dock_door_maintenance_windows"]["created"] == 0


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


def _scheduled(document: dict) -> dict:
    return next(
        row
        for row in document["dock_door_maintenance_windows"]
        if row["work"] == "Leveller overhaul"
    )


def test_snapshot_ops26_guards(conn: sqlite3.Connection) -> None:
    seed_ops26(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_door(document: dict) -> None:
        _scheduled(document)["door_code"] = "dock-1"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_door)

    def unknown_door(document: dict) -> None:
        _scheduled(document)["door_code"] = "DOCK-99"

    assert "not in the door register" in _rejected_fresh(snapshot, unknown_door)

    def offset_start(document: dict) -> None:
        _scheduled(document)["starts_at"] = "2026-12-28T08:00:00+02:00"

    assert "not canonical" in _rejected_fresh(snapshot, offset_start)

    def end_before_start(document: dict) -> None:
        _scheduled(document)["ends_at"] = "2026-12-28T05:00:00Z"

    assert "must be after" in _rejected_fresh(snapshot, end_before_start)

    def window_too_long(document: dict) -> None:
        _scheduled(document)["ends_at"] = "2027-04-28T18:00:00Z"

    assert "cannot exceed 92 days" in _rejected_fresh(snapshot, window_too_long)

    def padded_work(document: dict) -> None:
        _scheduled(document)["work"] = " Leveller overhaul "

    assert "not canonical" in _rejected_fresh(snapshot, padded_work)

    def invisible_work(document: dict) -> None:
        _scheduled(document)["work"] = "Leveller\u200b overhaul"

    assert _rejected_fresh(snapshot, invisible_work)

    def spaced_contractor(document: dict) -> None:
        _scheduled(document)["contractor"] = "Doorworks  Ltd"

    assert "not canonical" in _rejected_fresh(snapshot, spaced_contractor)

    def lowercase_work_order(document: dict) -> None:
        _scheduled(document)["work_order"] = "wo-1042"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_work_order)


def test_snapshot_ops26_closing_guards(conn: sqlite3.Connection) -> None:
    seed_ops26(conn)
    snapshot = interchange.export_snapshot(conn)

    def bogus_status(document: dict) -> None:
        _scheduled(document)["status"] = "pending"

    assert _rejected_fresh(snapshot, bogus_status)

    def scheduled_with_closing(document: dict) -> None:
        row = _scheduled(document)
        row["closed_at"] = row["updated_at"]
        row["closed_by"] = row["updated_by"]

    assert "closed_at disagrees" in _rejected_fresh(snapshot, scheduled_with_closing)

    def completed_without_closing(document: dict) -> None:
        row = next(
            r for r in document["dock_door_maintenance_windows"] if r["status"] == "completed"
        )
        row["closed_at"] = ""
        row["closed_by"] = ""

    assert "closed_at disagrees" in _rejected_fresh(snapshot, completed_without_closing)

    def closing_disagrees(document: dict) -> None:
        row = next(
            r for r in document["dock_door_maintenance_windows"] if r["status"] == "completed"
        )
        row["closed_at"] = "2027-01-01T00:00:00Z"

    assert "closing stamps disagree" in _rejected_fresh(snapshot, closing_disagrees)

    def lookalike_actor(document: dict) -> None:
        _scheduled(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        _scheduled(document)["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)

    def overlapping_scheduled(document: dict) -> None:
        row = copy.deepcopy(_scheduled(document))
        row["starts_at"] = "2026-12-28T07:00:00Z"
        row["ends_at"] = "2026-12-28T19:00:00Z"
        row["work"] = "Second crew, same door"
        document["dock_door_maintenance_windows"].append(row)
        document["counts"]["dock_door_maintenance_windows"] += 1

    assert "already has maintenance" in _rejected_fresh(snapshot, overlapping_scheduled)


def test_snapshot_ops26_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops26(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE dock_door_maintenance_windows")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["dock_door_maintenance_windows"] == []
    with pytest.raises(ValidationError, match="dock_door_maintenance_windows"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="dock_door_maintenance_windows"):
        transfer.export_csv(conn, "dock_door_maintenance_windows")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_maintenance_incoherent" not in names
    assert "dock_door_maintenance_stale" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "dock_door_maintenance_windows_alerts" not in checks


def test_ops26_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops26(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_maintenance_incoherent" not in names
    assert "dock_door_maintenance_stale" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["dock_door_maintenance_windows_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "dock_door_maintenance_windows")
    assert text.splitlines()[0].startswith("door_code,starts_at,ends_at,work")
    assert "DOCK-1,2026-12-28T06:00:00Z,2026-12-28T18:00:00Z,Leveller overhaul" in text
    assert len(text.splitlines()) == 5

    # A scheduled window long past its end was never closed out.
    conn.execute(
        "INSERT INTO dock_door_maintenance_windows (door_code, starts_at, "
        "ends_at, work, contractor, work_order, status, created_at, "
        "created_by, updated_at, updated_by, closed_at, closed_by) VALUES "
        "('DOCK-1', '2024-01-01T06:00:00Z', '2024-01-01T18:00:00Z', "
        "'Forgotten overhaul', '', '', 'scheduled', '2023-12-01T00:00:00Z', "
        "'ops', '2023-12-01T00:00:00Z', 'ops', '', '')"
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_maintenance_stale" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["dock_door_maintenance_windows_alerts"]["status"] == "degraded"
    assert checks["dock_door_maintenance_windows_alerts"]["stale_windows"] == 1

    # Corrupt the data the way hand edits could: a padded work
    # description, an overlapping scheduled window, and one for a
    # door that is gone.
    conn.executescript(
        """
        UPDATE dock_door_maintenance_windows SET work = ' Leveller overhaul '
        WHERE work = 'Leveller overhaul';
        INSERT INTO dock_door_maintenance_windows (door_code, starts_at,
            ends_at, work, contractor, work_order, status, created_at,
            created_by, updated_at, updated_by, closed_at, closed_by)
        VALUES ('DOCK-1', '2026-12-28T07:00:00Z', '2026-12-28T19:00:00Z',
            'Second crew, same door', '', '', 'scheduled',
            '2026-12-26T00:00:00Z', 'ops', '2026-12-26T00:00:00Z', 'ops',
            '', '');
        INSERT INTO dock_door_maintenance_windows (door_code, starts_at,
            ends_at, work, contractor, work_order, status, created_at,
            created_by, updated_at, updated_by, closed_at, closed_by)
        VALUES ('DOCK-99', '2027-01-05T06:00:00Z', '2027-01-05T18:00:00Z',
            'Ghost door overhaul', '', '', 'scheduled',
            '2026-12-26T00:00:00Z', 'ops', '2026-12-26T00:00:00Z', 'ops',
            '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "dock_door_maintenance_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded work, the overlapping pair, and the ghost door.
    assert checks["dock_door_maintenance_windows_alerts"]["incoherent_windows"] == 3
