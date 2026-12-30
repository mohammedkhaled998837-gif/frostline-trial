"""Snapshot v42 completeness: pallet holds."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, pallethold, pallets, transfer
from frostline.errors import ValidationError
from frostline.timeutil import parse_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops37(conn: sqlite3.Connection) -> None:
    pallets.create_pallet_type(conn, code="EUR-1", name="EUR exchange pallet", deposit_cents=1250)
    pallets.create_pallet_type(conn, code="PLASTIC-1", name="Plastic pallet")
    pallethold.place_hold(
        conn,
        "EUR-1",
        "Deck boards cracked across the pool",
        category="damage",
        severity="critical",
        note="Quarantine bay 4",
        review_by="2027-01-15",
        actor="ops",
    )
    # A released hold and its replacement both restore.
    first = pallethold.place_hold(conn, "PLASTIC-1", "Fork entry split", actor="ops")
    pallethold.release_hold(conn, first["id"], note="Batch replaced", actor="ops")
    pallethold.place_hold(
        conn, "PLASTIC-1", "Inspection overdue", category="inspection", actor="ops"
    )


def test_snapshot_v42_round_trip_ops37(conn: sqlite3.Connection) -> None:
    seed_ops37(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["pallet_holds"] == 3
    statuses = [row["status"] for row in snapshot["pallet_holds"]]
    assert statuses.count("active") == 2
    assert statuses.count("released") == 1

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["pallet_holds"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["pallet_holds"] == snapshot["pallet_holds"]
        assert pallethold.check_pallet_hold(fresh, "EUR-1")["on_hold"] is True
        assert (
            pallethold.check_pallet_hold(fresh, "PLASTIC-1")["hold"]["reason"]
            == "Inspection overdue"
        )

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["pallet_holds"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["pallet_holds"]["skipped"] == 3

        # A reworded active hold overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["pallet_holds"]:
            if row["reason"] == "Inspection overdue":
                row["reason"] = "Inspection overdue by a month"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        reasons = {h["reason"] for h in pallethold.list_holds(fresh, pallet_code="PLASTIC-1")}
        assert "Inspection overdue by a month" in reasons

        # The source releasing an active hold releases it here;
        # the older document cannot then resurrect it.
        released = copy.deepcopy(snapshot)
        for row in released["pallet_holds"]:
            if row["reason"] == "Deck boards cracked across the pool":
                created = parse_ts(row["created_at"])
                released_stamp = (created + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                row["status"] = "released"
                row["updated_at"] = released_stamp
                row["updated_by"] = "crew"
                row["released_at"] = released_stamp
                row["released_by"] = "crew"
                row["release_note"] = "Pool repaired and load tested"
        summary = interchange.import_snapshot(fresh, released, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert pallethold.check_pallet_hold(fresh, "EUR-1")["on_hold"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v41_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 41,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["pallet_holds"]["created"] == 0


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
    rows = document["pallet_holds"]
    return next(row for row in rows if row["reason"].startswith("Deck boards"))


def test_snapshot_ops37_guards(conn: sqlite3.Connection) -> None:
    seed_ops37(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_code(document: dict) -> None:
        _active(document)["pallet_code"] = "eur-1"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_code)

    def unknown_type(document: dict) -> None:
        _active(document)["pallet_code"] = "GHOST-9"

    assert "not in the pallet type register" in _rejected_fresh(snapshot, unknown_type)

    def padded_reason(document: dict) -> None:
        _active(document)["reason"] = " Deck boards cracked across the pool "

    assert "not canonical" in _rejected_fresh(snapshot, padded_reason)

    def invisible_note(document: dict) -> None:
        _active(document)["note"] = "Quarantine\u200b bay 4"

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
        row["reason"] = "Second hold, same pool"
        document["pallet_holds"].append(row)
        document["counts"]["pallet_holds"] += 1

    assert "already has active" in _rejected_fresh(snapshot, second_active)


def test_snapshot_ops37_release_guards(conn: sqlite3.Connection) -> None:
    seed_ops37(conn)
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
        row = next(r for r in document["pallet_holds"] if r["status"] == "released")
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_note"] = ""

    assert "released_at disagrees" in _rejected_fresh(snapshot, released_without_release)

    def release_disagrees(document: dict) -> None:
        row = next(r for r in document["pallet_holds"] if r["status"] == "released")
        row["released_at"] = "2027-01-01T00:00:00Z"

    assert "release stamps disagree" in _rejected_fresh(snapshot, release_disagrees)

    def lookalike_actor(document: dict) -> None:
        _active(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        _active(document)["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops37_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops37(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE pallet_holds")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["pallet_holds"] == []
    with pytest.raises(ValidationError, match="pallet_holds"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="pallet_holds"):
        transfer.export_csv(conn, "pallet_holds")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "pallet_hold_incoherent" not in names
    assert "pallet_hold_retired_type" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "pallet_holds_alerts" not in checks


def test_ops37_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops37(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "pallet_hold_incoherent" not in names
    assert "pallet_hold_retired_type" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["pallet_holds_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "pallet_holds")
    assert text.splitlines()[0].startswith("pallet_code,category,severity,reason,note,review_by")
    assert (
        "EUR-1,damage,critical,Deck boards cracked across the pool,"
        "Quarantine bay 4,2027-01-15,active" in text
    )
    assert len(text.splitlines()) == 4

    # An active hold left on a retired type needs attention.
    pallets.retire_pallet_type(conn, "EUR-1")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "pallet_hold_retired_type" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["pallet_holds_alerts"]["status"] == "degraded"
    assert checks["pallet_holds_alerts"]["retired_type_holds"] == 1

    # Corrupt the data the way hand edits could: a padded reason,
    # a second active hold, and one for a type that is gone.
    conn.executescript(
        """
        UPDATE pallet_holds
        SET reason = ' Deck boards cracked across the pool '
        WHERE reason = 'Deck boards cracked across the pool';
        DROP INDEX idx_pallet_holds_active_identity;
        INSERT INTO pallet_holds (pallet_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('PLASTIC-1', 'inspection', 'major', 'Second active hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        INSERT INTO pallet_holds (pallet_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('GHOST-9', 'inspection', 'major', 'Ghost type hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "pallet_hold_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded reason, the two-active pair, and the ghost type.
    assert checks["pallet_holds_alerts"]["incoherent_holds"] == 3
