"""Snapshot v26 completeness: holiday packs and their entries."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import holidaypack, holidays, interchange, observability, transfer
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops21(conn: sqlite3.Connection) -> None:
    holidaypack.create_pack(
        conn,
        "eg-2027",
        "Egypt public holidays 2027",
        description="Published calendar",
        source="Official gazette",
        actor="ops",
    )
    holidaypack.add_entry(
        conn, "EG-2027", "2027-01-07", "Coptic Christmas", recurring=True, actor="ops"
    )
    holidaypack.add_entry(
        conn,
        "EG-2027",
        "2027-04-25",
        "Sinai Liberation Day",
        note="National day",
        actor="ops",
    )
    holidaypack.create_pack(conn, "shutdown-2027", "Winter shutdown 2027", actor="ops")
    holidaypack.add_entry(conn, "SHUTDOWN-2027", "2027-12-24", "Shutdown day", actor="ops")


def test_snapshot_v26_round_trip_ops21(conn: sqlite3.Connection) -> None:
    seed_ops21(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["holiday_packs"] == 2
    assert snapshot["counts"]["holiday_pack_entries"] == 3
    assert snapshot["holiday_packs"][0]["code"] == "EG-2027"

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["holiday_packs"]["created"] == 2
        assert summary["counts"]["holiday_pack_entries"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["holiday_packs"] == snapshot["holiday_packs"]
        assert restored["holiday_pack_entries"] == snapshot["holiday_pack_entries"]
        # Restoring a pack changes no calendar until it is applied.
        assert holidays.list_holidays(fresh) == []
        applied = holidaypack.apply_pack(fresh, "EG-2027", actor="ops")
        assert applied["created_count"] == 2
        assert len(holidays.list_holidays(fresh, year=2028)) == 1

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["holiday_packs"]["updated"] == 2
        assert converged["counts"]["holiday_pack_entries"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["holiday_pack_entries"]["skipped"] == 3

        # A republished pack name overwrites under update.
        republished = copy.deepcopy(snapshot)
        republished["holiday_packs"][0]["name"] = "Egypt holidays, revised"
        summary = interchange.import_snapshot(fresh, republished, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert holidaypack.get_pack(fresh, "EG-2027")["name"] == "Egypt holidays, revised"
    finally:
        fresh.close()


def test_snapshot_v25_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 25,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["holiday_packs"]["created"] == 0
    assert summary["counts"]["holiday_pack_entries"]["created"] == 0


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


def test_snapshot_ops21_guards(conn: sqlite3.Connection) -> None:
    seed_ops21(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_code(document: dict) -> None:
        document["holiday_packs"][0]["code"] = "eg-2027"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_code)

    def padded_name(document: dict) -> None:
        document["holiday_packs"][0]["name"] = "Egypt  public holidays 2027"

    assert "not canonical" in _rejected_fresh(snapshot, padded_name)

    def lookalike_actor(document: dict) -> None:
        document["holiday_packs"][0]["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def entry_without_pack(document: dict) -> None:
        document["holiday_packs"] = [
            row for row in document["holiday_packs"] if row["code"] != "SHUTDOWN-2027"
        ]
        document["counts"]["holiday_packs"] = 1

    assert "no pack" in _rejected_fresh(snapshot, entry_without_pack)

    def unpadded_date(document: dict) -> None:
        document["holiday_pack_entries"][0]["holiday_date"] = "2027-1-07"

    assert _rejected_fresh(snapshot, unpadded_date)

    def impossible_date(document: dict) -> None:
        document["holiday_pack_entries"][0]["holiday_date"] = "2027-02-30"

    assert _rejected_fresh(snapshot, impossible_date)

    def bad_recurring(document: dict) -> None:
        document["holiday_pack_entries"][0]["recurring"] = 2

    assert "0 or 1" in _rejected_fresh(snapshot, bad_recurring)

    def occurrence_collision(document: dict) -> None:
        clash = copy.deepcopy(document["holiday_pack_entries"][0])
        clash["holiday_date"] = "2028-01-07"
        clash["recurring"] = 0
        document["holiday_pack_entries"].append(clash)
        document["counts"]["holiday_pack_entries"] = 4

    assert "already has" in _rejected_fresh(snapshot, occurrence_collision)

    def updated_before_created(document: dict) -> None:
        document["holiday_pack_entries"][0]["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops21_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops21(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE holiday_pack_entries")
    conn.execute("DROP TABLE holiday_packs")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["holiday_packs"] == []
    assert exported["holiday_pack_entries"] == []
    with pytest.raises(ValidationError, match="holiday_packs"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="holiday_packs"):
        transfer.export_csv(conn, "holiday_packs")
    with pytest.raises(ValidationError, match="holiday_pack_entries"):
        transfer.export_csv(conn, "holiday_pack_entries")
    # Doctor and health skip the absent tables instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "holiday_pack_incoherent" not in names
    assert "holiday_pack_entry_incoherent" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "holiday_packs_alerts" not in checks


def test_ops21_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops21(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "holiday_pack_incoherent" not in names
    assert "holiday_pack_entry_incoherent" not in names
    assert "holiday_pack_empty" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["holiday_packs_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "holiday_packs")
    assert text.splitlines()[0].startswith("code,name,description,source")
    assert "EG-2027,Egypt public holidays 2027" in text
    assert len(text.splitlines()) == 3
    text = transfer.export_csv(conn, "holiday_pack_entries")
    assert text.splitlines()[0].startswith("pack_code,holiday_date,name,recurring")
    assert "EG-2027,2027-01-07,Coptic Christmas,1" in text
    assert len(text.splitlines()) == 4

    # A pack with no entries cannot be applied.
    holidaypack.create_pack(conn, "EMPTY-2027", "Nothing yet", actor="ops")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "holiday_pack_empty" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["holiday_packs_alerts"]["status"] == "degraded"
    assert checks["holiday_packs_alerts"]["empty_packs"] == 1

    # Corrupt the data the way hand edits could: a double-spaced
    # pack name, an impossible entry date, and an entry whose
    # pack does not exist.
    conn.executescript(
        """
        UPDATE holiday_packs SET name = 'Egypt  holidays'
        WHERE code = 'EG-2027';
        UPDATE holiday_pack_entries SET holiday_date = '2027-02-30'
        WHERE pack_code = 'EG-2027' AND name = 'Coptic Christmas';
        INSERT INTO holiday_pack_entries (pack_code, holiday_date, name,
            recurring, note, created_at, created_by, updated_at, updated_by)
        VALUES ('GHOST', '2027-05-01', 'May Day', 0, '',
            '2026-12-26T00:00:00Z', 'ops', '2026-12-26T00:00:00Z', 'ops');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "holiday_pack_incoherent" in names
    assert "holiday_pack_entry_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["holiday_packs_alerts"]["incoherent_packs"] == 1
    assert checks["holiday_packs_alerts"]["incoherent_entries"] == 2
