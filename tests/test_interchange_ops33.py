"""Snapshot v38 completeness: customer holds."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import backup as backup_module
from frostline import catalog, customerhold, interchange, observability, transfer
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.timeutil import parse_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops33(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="BETA", name="Beta Retail", billing_terms_days=30)
    customerhold.place_hold(
        conn,
        "ACME",
        "Sanctions screening match under review",
        category="compliance",
        severity="critical",
        note="Legal reviewing ownership",
        review_by="2027-01-15",
        actor="ops",
    )
    # A released hold and its replacement both restore.
    first = customerhold.place_hold(conn, "BETA", "Missing tax certificate", actor="ops")
    customerhold.release_hold(conn, first["id"], note="Certificate filed", actor="ops")
    customerhold.place_hold(
        conn, "BETA", "Disputed chargeback on last invoice", category="dispute", actor="ops"
    )


def test_snapshot_v38_round_trip_ops33(conn: sqlite3.Connection) -> None:
    seed_ops33(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["customer_holds"] == 3
    statuses = [row["status"] for row in snapshot["customer_holds"]]
    assert statuses.count("active") == 2
    assert statuses.count("released") == 1

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["customer_holds"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["customer_holds"] == snapshot["customer_holds"]
        assert customerhold.check_customer_hold(fresh, "ACME")["on_hold"] is True
        assert (
            customerhold.check_customer_hold(fresh, "BETA")["hold"]["reason"]
            == "Disputed chargeback on last invoice"
        )

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["customer_holds"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["customer_holds"]["skipped"] == 3

        # A reworded active hold overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["customer_holds"]:
            if row["reason"] == "Disputed chargeback on last invoice":
                row["reason"] = "Disputed chargeback on last two invoices"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        reasons = {h["reason"] for h in customerhold.list_holds(fresh, customer_code="BETA")}
        assert "Disputed chargeback on last two invoices" in reasons

        # The source releasing an active hold releases it here;
        # the older document cannot then resurrect it.
        released = copy.deepcopy(snapshot)
        for row in released["customer_holds"]:
            if row["reason"] == "Sanctions screening match under review":
                created = parse_ts(row["created_at"])
                released_stamp = (created + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                row["status"] = "released"
                row["updated_at"] = released_stamp
                row["updated_by"] = "crew"
                row["released_at"] = released_stamp
                row["released_by"] = "crew"
                row["release_note"] = "Screening cleared by legal"
        summary = interchange.import_snapshot(fresh, released, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert customerhold.check_customer_hold(fresh, "ACME")["on_hold"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v37_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 37,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["customer_holds"]["created"] == 0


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
    rows = document["customer_holds"]
    return next(row for row in rows if row["reason"].startswith("Sanctions"))


def test_snapshot_ops33_guards(conn: sqlite3.Connection) -> None:
    seed_ops33(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_customer(document: dict) -> None:
        _active(document)["customer_code"] = "acme"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_customer)

    def unknown_customer(document: dict) -> None:
        _active(document)["customer_code"] = "GHOST"

    assert "not in the customer register" in _rejected_fresh(snapshot, unknown_customer)

    def padded_reason(document: dict) -> None:
        _active(document)["reason"] = " Sanctions screening match under review "

    assert "not canonical" in _rejected_fresh(snapshot, padded_reason)

    def invisible_note(document: dict) -> None:
        _active(document)["note"] = "Legal\u200b reviewing ownership"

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
        row["reason"] = "Second hold, same customer"
        document["customer_holds"].append(row)
        document["counts"]["customer_holds"] += 1

    assert "already has active" in _rejected_fresh(snapshot, second_active)


def test_snapshot_ops33_release_guards(conn: sqlite3.Connection) -> None:
    seed_ops33(conn)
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
        row = next(r for r in document["customer_holds"] if r["status"] == "released")
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_note"] = ""

    assert "released_at disagrees" in _rejected_fresh(snapshot, released_without_release)

    def release_disagrees(document: dict) -> None:
        row = next(r for r in document["customer_holds"] if r["status"] == "released")
        row["released_at"] = "2027-01-01T00:00:00Z"

    assert "release stamps disagree" in _rejected_fresh(snapshot, release_disagrees)

    def lookalike_actor(document: dict) -> None:
        _active(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        _active(document)["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops33_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops33(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE customer_holds")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["customer_holds"] == []
    with pytest.raises(ValidationError, match="customer_holds"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="customer_holds"):
        transfer.export_csv(conn, "customer_holds")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "customer_hold_incoherent" not in names
    assert "customer_hold_closed_customer" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "customer_holds_alerts" not in checks


def test_ops33_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops33(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "customer_hold_incoherent" not in names
    assert "customer_hold_closed_customer" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["customer_holds_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "customer_holds")
    assert text.splitlines()[0].startswith("customer_code,category,severity,reason,note,review_by")
    assert (
        "ACME,compliance,critical,Sanctions screening match under review,"
        "Legal reviewing ownership,2027-01-15,active" in text
    )
    assert len(text.splitlines()) == 4

    # An active hold left on a closed customer needs attention.
    catalog.set_customer_status(conn, "ACME", "closed")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "customer_hold_closed_customer" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["customer_holds_alerts"]["status"] == "degraded"
    assert checks["customer_holds_alerts"]["closed_customer_holds"] == 1

    # Corrupt the data the way hand edits could: a padded reason,
    # a second active hold, and one for a customer that is gone.
    conn.executescript(
        """
        UPDATE customer_holds
        SET reason = ' Sanctions screening match under review '
        WHERE reason = 'Sanctions screening match under review';
        DROP INDEX idx_customer_holds_active_identity;
        INSERT INTO customer_holds (customer_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('BETA', 'dispute', 'major', 'Second active hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        INSERT INTO customer_holds (customer_code, category,
            severity, reason, note, review_by, status, created_at,
            created_by, updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('GHOST', 'dispute', 'major', 'Ghost customer hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "customer_hold_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded reason, the two-active pair, and the ghost customer.
    assert checks["customer_holds_alerts"]["incoherent_holds"] == 3
