"""Snapshot v40 completeness: asset holds."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import assethold, assets, interchange, observability, transfer
from frostline import backup as backup_module
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.timeutil import parse_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _asset(conn: sqlite3.Connection, code: str, name: str) -> None:
    assets.register_asset(
        conn,
        code=code,
        name=name,
        category="handling",
        acquired_on="2024-01-15",
        cost_cents=900000,
        salvage_cents=90000,
        useful_life_months=60,
    )


def seed_ops35(conn: sqlite3.Connection) -> None:
    _asset(conn, "FORK-1", "Reach forklift")
    _asset(conn, "COMP-01", "Air compressor")
    assethold.place_hold(
        conn,
        "FORK-1",
        "Mast chain cracked at the anchor",
        category="damage",
        severity="critical",
        note="Keys locked away",
        review_by="2027-01-15",
        actor="ops",
    )
    # A released hold and its replacement both restore.
    first = assethold.place_hold(conn, "COMP-01", "Oil weeping at the separator", actor="ops")
    assethold.release_hold(conn, first["id"], note="Separator replaced", actor="ops")
    assethold.place_hold(
        conn, "COMP-01", "Pressure switch drifting", category="inspection", actor="ops"
    )


def test_snapshot_v40_round_trip_ops35(conn: sqlite3.Connection) -> None:
    seed_ops35(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["asset_holds"] == 3
    statuses = [row["status"] for row in snapshot["asset_holds"]]
    assert statuses.count("active") == 2
    assert statuses.count("released") == 1

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["asset_holds"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["asset_holds"] == snapshot["asset_holds"]
        assert assethold.check_asset_hold(fresh, "FORK-1")["on_hold"] is True
        assert (
            assethold.check_asset_hold(fresh, "COMP-01")["hold"]["reason"]
            == "Pressure switch drifting"
        )

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["asset_holds"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["asset_holds"]["skipped"] == 3

        # A reworded active hold overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["asset_holds"]:
            if row["reason"] == "Pressure switch drifting":
                row["reason"] = "Pressure switch drifting further"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        reasons = {h["reason"] for h in assethold.list_holds(fresh, asset_code="COMP-01")}
        assert "Pressure switch drifting further" in reasons

        # The source releasing an active hold releases it here;
        # the older document cannot then resurrect it.
        released = copy.deepcopy(snapshot)
        for row in released["asset_holds"]:
            if row["reason"] == "Mast chain cracked at the anchor":
                created = parse_ts(row["created_at"])
                released_stamp = (created + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                row["status"] = "released"
                row["updated_at"] = released_stamp
                row["updated_by"] = "crew"
                row["released_at"] = released_stamp
                row["released_by"] = "crew"
                row["release_note"] = "Chain replaced and load tested"
        summary = interchange.import_snapshot(fresh, released, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert assethold.check_asset_hold(fresh, "FORK-1")["on_hold"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v39_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 39,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["asset_holds"]["created"] == 0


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
    rows = document["asset_holds"]
    return next(row for row in rows if row["reason"].startswith("Mast chain"))


def test_snapshot_ops35_guards(conn: sqlite3.Connection) -> None:
    seed_ops35(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_asset(document: dict) -> None:
        _active(document)["asset_code"] = "fork-1"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_asset)

    def unknown_asset(document: dict) -> None:
        _active(document)["asset_code"] = "GHOST-9"

    assert "not in the asset register" in _rejected_fresh(snapshot, unknown_asset)

    def padded_reason(document: dict) -> None:
        _active(document)["reason"] = " Mast chain cracked at the anchor "

    assert "not canonical" in _rejected_fresh(snapshot, padded_reason)

    def invisible_note(document: dict) -> None:
        _active(document)["note"] = "Keys\u200b locked away"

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
        row["reason"] = "Second hold, same asset"
        document["asset_holds"].append(row)
        document["counts"]["asset_holds"] += 1

    assert "already has active" in _rejected_fresh(snapshot, second_active)


def test_snapshot_ops35_release_guards(conn: sqlite3.Connection) -> None:
    seed_ops35(conn)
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
        row = next(r for r in document["asset_holds"] if r["status"] == "released")
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_note"] = ""

    assert "released_at disagrees" in _rejected_fresh(snapshot, released_without_release)

    def release_disagrees(document: dict) -> None:
        row = next(r for r in document["asset_holds"] if r["status"] == "released")
        row["released_at"] = "2027-01-01T00:00:00Z"

    assert "release stamps disagree" in _rejected_fresh(snapshot, release_disagrees)

    def lookalike_actor(document: dict) -> None:
        _active(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        _active(document)["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops35_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops35(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE asset_holds")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["asset_holds"] == []
    with pytest.raises(ValidationError, match="asset_holds"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="asset_holds"):
        transfer.export_csv(conn, "asset_holds")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "asset_hold_incoherent" not in names
    assert "asset_hold_disposed_asset" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "asset_holds_alerts" not in checks


def test_ops35_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops35(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "asset_hold_incoherent" not in names
    assert "asset_hold_disposed_asset" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["asset_holds_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "asset_holds")
    assert text.splitlines()[0].startswith("asset_code,category,severity,reason,note,review_by")
    assert (
        "FORK-1,damage,critical,Mast chain cracked at the anchor,"
        "Keys locked away,2027-01-15,active" in text
    )
    assert len(text.splitlines()) == 4

    # An active hold left on a disposed asset needs attention.
    assets.dispose_asset(conn, "FORK-1", disposed_on="2026-12-01", kind="scrap")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "asset_hold_disposed_asset" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["asset_holds_alerts"]["status"] == "degraded"
    assert checks["asset_holds_alerts"]["disposed_asset_holds"] == 1

    # Corrupt the data the way hand edits could: a padded reason,
    # a second active hold, and one for an asset that is gone.
    conn.executescript(
        """
        UPDATE asset_holds
        SET reason = ' Mast chain cracked at the anchor '
        WHERE reason = 'Mast chain cracked at the anchor';
        DROP INDEX idx_asset_holds_active_identity;
        INSERT INTO asset_holds (asset_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('COMP-01', 'inspection', 'major', 'Second active hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        INSERT INTO asset_holds (asset_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('GHOST-9', 'inspection', 'major', 'Ghost asset hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "asset_hold_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded reason, the two-active pair, and the ghost asset.
    assert checks["asset_holds_alerts"]["incoherent_holds"] == 3
