"""Snapshot v28 completeness: chamber defrost schedules."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import chambers, defrost, interchange, observability, transfer
from frostline import db as db_module
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops23(conn: sqlite3.Connection) -> None:
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer one",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    chambers.create_chamber(
        conn,
        code="CH-01",
        name="Chiller one",
        kind="chiller",
        temp_min_milli=0,
        temp_max_milli=5_000,
        target_milli=2_000,
    )
    defrost.create_schedule(conn, "FZ-01", "monday", "02:30", 45, note="Coil defrost", actor="ops")
    # Touching the first run's end shares the chamber cleanly.
    defrost.create_schedule(conn, "FZ-01", "monday", "03:15", 30, actor="ops")
    # Sunday night spills into Monday small hours.
    defrost.create_schedule(conn, "FZ-01", "sunday", "23:40", 45, actor="ops")
    # A parked seasonal pattern restores parked.
    defrost.create_schedule(conn, "CH-01", "wednesday", "01:00", 30, enabled=False, actor="ops")


def test_snapshot_v28_round_trip_ops23(conn: sqlite3.Connection) -> None:
    seed_ops23(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["chamber_defrost_schedules"] == 4
    assert snapshot["chamber_defrost_schedules"][0]["chamber_code"] == "CH-01"

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["chamber_defrost_schedules"]["created"] == 4

        restored = interchange.export_snapshot(fresh)
        assert restored["chamber_defrost_schedules"] == snapshot["chamber_defrost_schedules"]
        # 2026-12-28 is a Monday; the Sunday run covers its small hours.
        check = defrost.check_defrost(fresh, "FZ-01", at="2026-12-28T00:10:00Z")
        assert check["defrosting"] is True
        assert len(check["current"]) == 1
        parked = defrost.list_schedules(fresh, chamber_code="CH-01")
        assert parked[0]["enabled"] is False

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["chamber_defrost_schedules"]["updated"] == 4

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["chamber_defrost_schedules"]["skipped"] == 4

        # A reworded, resized run overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["chamber_defrost_schedules"]:
            if (
                row["chamber_code"] == "FZ-01"
                and row["weekday"] == 0
                and row["starts_at"] == "03:15"
            ):
                row["note"] = "Second coil"
                row["duration_minutes"] = 20
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        shown = defrost.list_schedules(fresh, chamber_code="FZ-01", weekday=0)
        assert shown[1]["note"] == "Second coil"
        assert shown[1]["duration_minutes"] == 20

        # Parking the Monday 02:30 run frees its slot for an enabled
        # replacement overlapping it, in the same document.
        swapped = copy.deepcopy(snapshot)
        for row in swapped["chamber_defrost_schedules"]:
            if (
                row["chamber_code"] == "FZ-01"
                and row["weekday"] == 0
                and row["starts_at"] == "02:30"
            ):
                row["enabled"] = 0
        replacement = copy.deepcopy(swapped["chamber_defrost_schedules"][1])
        replacement.update(
            chamber_code="FZ-01", weekday=0, starts_at="02:45", duration_minutes=30, enabled=1
        )
        swapped["chamber_defrost_schedules"].append(replacement)
        swapped["counts"]["chamber_defrost_schedules"] = 5
        summary = interchange.import_snapshot(fresh, swapped, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        check = defrost.check_defrost(fresh, "FZ-01", at="2026-12-28T02:50:00Z")
        assert check["defrosting"] is True
        assert len(check["current"]) == 1
        assert check["current"][0]["starts_at"] == "02:45"
    finally:
        fresh.close()


def test_snapshot_v27_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 27,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["chamber_defrost_schedules"]["created"] == 0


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


def test_snapshot_ops23_guards(conn: sqlite3.Connection) -> None:
    seed_ops23(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_chamber(document: dict) -> None:
        document["chamber_defrost_schedules"][0]["chamber_code"] = "ch-01"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_chamber)

    def unknown_chamber(document: dict) -> None:
        document["chamber_defrost_schedules"][0]["chamber_code"] = "FZ-99"

    assert "not in the chamber register" in _rejected_fresh(snapshot, unknown_chamber)

    def unpadded_start(document: dict) -> None:
        document["chamber_defrost_schedules"][0]["starts_at"] = "1:00"

    assert "not canonical" in _rejected_fresh(snapshot, unpadded_start)

    def midnight_start(document: dict) -> None:
        document["chamber_defrost_schedules"][0]["starts_at"] = "24:00"

    assert _rejected_fresh(snapshot, midnight_start)

    def weekday_out_of_range(document: dict) -> None:
        document["chamber_defrost_schedules"][0]["weekday"] = 7

    assert "between 0 and 6" in _rejected_fresh(snapshot, weekday_out_of_range)

    def weekday_named(document: dict) -> None:
        document["chamber_defrost_schedules"][0]["weekday"] = "wednesday"

    assert _rejected_fresh(snapshot, weekday_named)

    def weekday_missing(document: dict) -> None:
        del document["chamber_defrost_schedules"][0]["weekday"]

    assert "weekday is required" in _rejected_fresh(snapshot, weekday_missing)

    def duration_zero(document: dict) -> None:
        document["chamber_defrost_schedules"][0]["duration_minutes"] = 0

    assert _rejected_fresh(snapshot, duration_zero)

    def duration_missing(document: dict) -> None:
        del document["chamber_defrost_schedules"][0]["duration_minutes"]

    assert "duration_minutes is required" in _rejected_fresh(snapshot, duration_missing)

    def enabled_not_flag(document: dict) -> None:
        document["chamber_defrost_schedules"][0]["enabled"] = 2

    assert _rejected_fresh(snapshot, enabled_not_flag)

    def updated_before_created(document: dict) -> None:
        document["chamber_defrost_schedules"][0]["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops23_overlap_guards(conn: sqlite3.Connection) -> None:
    seed_ops23(conn)
    snapshot = interchange.export_snapshot(conn)

    def padded_note(document: dict) -> None:
        for row in document["chamber_defrost_schedules"]:
            if row["note"]:
                row["note"] = f" {row['note']} "

    assert "not canonical" in _rejected_fresh(snapshot, padded_note)

    def lookalike_actor(document: dict) -> None:
        document["chamber_defrost_schedules"][0]["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def overlapping_enabled(document: dict) -> None:
        clash = copy.deepcopy(document["chamber_defrost_schedules"][1])
        clash.update(weekday=0, starts_at="02:45", duration_minutes=30, enabled=1)
        document["chamber_defrost_schedules"].append(clash)
        document["counts"]["chamber_defrost_schedules"] = 5

    assert "overlaps schedule" in _rejected_fresh(snapshot, overlapping_enabled)

    def sunday_spill_overlap(document: dict) -> None:
        clash = copy.deepcopy(document["chamber_defrost_schedules"][1])
        clash.update(weekday=0, starts_at="00:10", duration_minutes=30, enabled=1)
        document["chamber_defrost_schedules"].append(clash)
        document["counts"]["chamber_defrost_schedules"] = 5

    assert "overlaps schedule" in _rejected_fresh(snapshot, sunday_spill_overlap)


def test_snapshot_ops23_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops23(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE chamber_defrost_schedules")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["chamber_defrost_schedules"] == []
    with pytest.raises(ValidationError, match="chamber_defrost_schedules"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="chamber_defrost_schedules"):
        transfer.export_csv(conn, "chamber_defrost_schedules")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_defrost_schedule_incoherent" not in names
    assert "chamber_defrost_schedule_decommissioned" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "chamber_defrost_schedules_alerts" not in checks


def test_ops23_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops23(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_defrost_schedule_incoherent" not in names
    assert "chamber_defrost_schedule_decommissioned" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["chamber_defrost_schedules_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "chamber_defrost_schedules")
    assert text.splitlines()[0].startswith("chamber_code,weekday,starts_at")
    assert "FZ-01,0,02:30,45" in text
    assert len(text.splitlines()) == 5

    # An enabled run on a decommissioned chamber needs attention.
    defrost.create_schedule(conn, "CH-01", "friday", "01:00", 30, actor="ops")
    chambers.update_chamber(conn, "CH-01", status="decommissioned")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_defrost_schedule_decommissioned" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["chamber_defrost_schedules_alerts"]["status"] == "degraded"
    assert checks["chamber_defrost_schedules_alerts"]["decommissioned_schedules"] == 1

    # Corrupt the data the way hand edits could: a padded note, an
    # overlapping enabled run, and a schedule whose chamber is gone.
    conn.executescript(
        """
        UPDATE chamber_defrost_schedules SET note = ' Coil defrost '
        WHERE chamber_code = 'FZ-01' AND weekday = 0 AND starts_at = '02:30';
        INSERT INTO chamber_defrost_schedules (chamber_code, weekday,
            starts_at, duration_minutes, note, enabled, created_at,
            created_by, updated_at, updated_by)
        VALUES ('FZ-01', 0, '00:10', 30, '', 1, '2026-12-26T00:00:00Z',
            'ops', '2026-12-26T00:00:00Z', 'ops');
        INSERT INTO chamber_defrost_schedules (chamber_code, weekday,
            starts_at, duration_minutes, note, enabled, created_at,
            created_by, updated_at, updated_by)
        VALUES ('FZ-99', 2, '01:00', 30, '', 1, '2026-12-26T00:00:00Z',
            'ops', '2026-12-26T00:00:00Z', 'ops');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "chamber_defrost_schedule_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["chamber_defrost_schedules_alerts"]["incoherent_schedules"] == 3
