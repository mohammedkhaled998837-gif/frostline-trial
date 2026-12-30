"""Snapshot v34 completeness: supplier quality holds."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, purchasing, supplierhold, transfer
from frostline.errors import ValidationError
from frostline.timeutil import parse_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops29(conn: sqlite3.Connection) -> None:
    purchasing.create_supplier(conn, code="GLOVE-CO", name="Glove Co")
    purchasing.create_supplier(conn, code="FILM-CO", name="Film Co")
    supplierhold.place_hold(
        conn,
        "GLOVE-CO",
        "Contamination in delivered gloves",
        category="contamination",
        severity="critical",
        note="Batch quarantined",
        review_by="2027-01-15",
        actor="ops",
    )
    # A released hold and its replacement both restore.
    first = supplierhold.place_hold(conn, "FILM-CO", "Missing certificates", actor="ops")
    supplierhold.release_hold(conn, first["id"], note="Certificates filed", actor="ops")
    supplierhold.place_hold(
        conn, "FILM-CO", "Temperature abuse in transit", category="temperature", actor="ops"
    )


def test_snapshot_v34_round_trip_ops29(conn: sqlite3.Connection) -> None:
    seed_ops29(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["supplier_quality_holds"] == 3
    statuses = [row["status"] for row in snapshot["supplier_quality_holds"]]
    assert statuses.count("active") == 2
    assert statuses.count("released") == 1

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["supplier_quality_holds"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["supplier_quality_holds"] == snapshot["supplier_quality_holds"]
        assert supplierhold.check_supplier_hold(fresh, "GLOVE-CO")["on_hold"] is True
        assert (
            supplierhold.check_supplier_hold(fresh, "FILM-CO")["hold"]["reason"]
            == "Temperature abuse in transit"
        )

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["supplier_quality_holds"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["supplier_quality_holds"]["skipped"] == 3

        # A reworded active hold overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["supplier_quality_holds"]:
            if row["reason"] == "Temperature abuse in transit":
                row["reason"] = "Temperature abuse in transit, logger flat"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        reasons = {h["reason"] for h in supplierhold.list_holds(fresh, supplier_code="FILM-CO")}
        assert "Temperature abuse in transit, logger flat" in reasons

        # The source releasing an active hold releases it here;
        # the older document cannot then resurrect it.
        released = copy.deepcopy(snapshot)
        for row in released["supplier_quality_holds"]:
            if row["reason"] == "Contamination in delivered gloves":
                created = parse_ts(row["created_at"])
                released_stamp = (created + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                row["status"] = "released"
                row["updated_at"] = released_stamp
                row["updated_by"] = "crew"
                row["released_at"] = released_stamp
                row["released_by"] = "crew"
                row["release_note"] = "Supplier requalified"
        summary = interchange.import_snapshot(fresh, released, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert supplierhold.check_supplier_hold(fresh, "GLOVE-CO")["on_hold"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v33_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 33,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["supplier_quality_holds"]["created"] == 0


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
    rows = document["supplier_quality_holds"]
    return next(row for row in rows if row["reason"].startswith("Contamination"))


def test_snapshot_ops29_guards(conn: sqlite3.Connection) -> None:
    seed_ops29(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_supplier(document: dict) -> None:
        _active(document)["supplier_code"] = "glove-co"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_supplier)

    def unknown_supplier(document: dict) -> None:
        _active(document)["supplier_code"] = "GHOST"

    assert "not in the supplier register" in _rejected_fresh(snapshot, unknown_supplier)

    def padded_reason(document: dict) -> None:
        _active(document)["reason"] = " Contamination in delivered gloves "

    assert "not canonical" in _rejected_fresh(snapshot, padded_reason)

    def invisible_note(document: dict) -> None:
        _active(document)["note"] = "Batch\u200b quarantined"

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
        row["reason"] = "Second hold, same supplier"
        document["supplier_quality_holds"].append(row)
        document["counts"]["supplier_quality_holds"] += 1

    assert "already has active quality hold" in _rejected_fresh(snapshot, second_active)


def test_snapshot_ops29_release_guards(conn: sqlite3.Connection) -> None:
    seed_ops29(conn)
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
        row = next(r for r in document["supplier_quality_holds"] if r["status"] == "released")
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_note"] = ""

    assert "released_at disagrees" in _rejected_fresh(snapshot, released_without_release)

    def release_disagrees(document: dict) -> None:
        row = next(r for r in document["supplier_quality_holds"] if r["status"] == "released")
        row["released_at"] = "2027-01-01T00:00:00Z"

    assert "release stamps disagree" in _rejected_fresh(snapshot, release_disagrees)

    def lookalike_actor(document: dict) -> None:
        _active(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        _active(document)["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops29_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops29(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE supplier_quality_holds")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["supplier_quality_holds"] == []
    with pytest.raises(ValidationError, match="supplier_quality_holds"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="supplier_quality_holds"):
        transfer.export_csv(conn, "supplier_quality_holds")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "supplier_quality_hold_incoherent" not in names
    assert "supplier_quality_hold_closed_supplier" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "supplier_quality_holds_alerts" not in checks


def test_ops29_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops29(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "supplier_quality_hold_incoherent" not in names
    assert "supplier_quality_hold_closed_supplier" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["supplier_quality_holds_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "supplier_quality_holds")
    assert text.splitlines()[0].startswith("supplier_code,category,severity,reason,note,review_by")
    assert (
        "GLOVE-CO,contamination,critical,Contamination in delivered gloves,"
        "Batch quarantined,2027-01-15,active" in text
    )
    assert len(text.splitlines()) == 4

    # An active hold left on a closed supplier needs attention.
    purchasing.set_supplier_status(conn, "GLOVE-CO", status="closed")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "supplier_quality_hold_closed_supplier" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["supplier_quality_holds_alerts"]["status"] == "degraded"
    assert checks["supplier_quality_holds_alerts"]["closed_supplier_holds"] == 1

    # Corrupt the data the way hand edits could: a padded reason,
    # a second active hold, and one for a supplier that is gone.
    conn.executescript(
        """
        UPDATE supplier_quality_holds
        SET reason = ' Contamination in delivered gloves '
        WHERE reason = 'Contamination in delivered gloves';
        DROP INDEX idx_supplier_quality_holds_active_identity;
        INSERT INTO supplier_quality_holds (supplier_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('FILM-CO', 'quality', 'major', 'Second active hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        INSERT INTO supplier_quality_holds (supplier_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('GHOST', 'quality', 'major', 'Ghost supplier hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "supplier_quality_hold_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded reason, the two-active pair, and the ghost supplier.
    assert checks["supplier_quality_holds_alerts"]["incoherent_holds"] == 3
