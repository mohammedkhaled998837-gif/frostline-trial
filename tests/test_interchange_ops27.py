"""Snapshot v32 completeness: customer credit holds."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import backup as backup_module
from frostline import catalog, credithold, interchange, observability, transfer
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.timeutil import parse_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops27(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="BETA", name="Beta Retail", billing_terms_days=30)
    credithold.place_hold(
        conn,
        "ACME",
        "Invoices 60 days overdue",
        note="Chased twice",
        exposure_cents=1_250_000,
        actor="ops",
    )
    # A released hold and its replacement both restore.
    first = credithold.place_hold(conn, "BETA", "Bounced payment", actor="ops")
    credithold.release_hold(conn, first["id"], note="Paid in full", actor="ops")
    credithold.place_hold(conn, "BETA", "Limit review", exposure_cents=500_000, actor="ops")


def test_snapshot_v32_round_trip_ops27(conn: sqlite3.Connection) -> None:
    seed_ops27(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["customer_credit_holds"] == 3
    statuses = [row["status"] for row in snapshot["customer_credit_holds"]]
    assert statuses.count("active") == 2
    assert statuses.count("released") == 1

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["customer_credit_holds"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["customer_credit_holds"] == snapshot["customer_credit_holds"]
        assert credithold.check_credit_hold(fresh, "ACME")["on_hold"] is True
        assert credithold.check_credit_hold(fresh, "BETA")["hold"]["reason"] == "Limit review"

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["customer_credit_holds"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["customer_credit_holds"]["skipped"] == 3

        # A reworded active hold overwrites under update.
        reworded = copy.deepcopy(snapshot)
        for row in reworded["customer_credit_holds"]:
            if row["reason"] == "Limit review":
                row["reason"] = "Limit review, second look"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        reasons = {h["reason"] for h in credithold.list_holds(fresh, customer_code="BETA")}
        assert "Limit review, second look" in reasons

        # The source releasing an active hold releases it here;
        # the older document cannot then resurrect it.
        released = copy.deepcopy(snapshot)
        for row in released["customer_credit_holds"]:
            if row["reason"] == "Invoices 60 days overdue":
                created = parse_ts(row["created_at"])
                released_stamp = (created + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                row["status"] = "released"
                row["updated_at"] = released_stamp
                row["updated_by"] = "crew"
                row["released_at"] = released_stamp
                row["released_by"] = "crew"
                row["release_note"] = "Settled"
        summary = interchange.import_snapshot(fresh, released, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert credithold.check_credit_hold(fresh, "ACME")["on_hold"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_v31_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 31,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["customer_credit_holds"]["created"] == 0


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
    return next(
        row for row in document["customer_credit_holds"] if row["reason"].startswith("Invoices")
    )


def test_snapshot_ops27_guards(conn: sqlite3.Connection) -> None:
    seed_ops27(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_customer(document: dict) -> None:
        _active(document)["customer_code"] = "acme"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_customer)

    def unknown_customer(document: dict) -> None:
        _active(document)["customer_code"] = "GHOST"

    assert "not in the customer register" in _rejected_fresh(snapshot, unknown_customer)

    def padded_reason(document: dict) -> None:
        _active(document)["reason"] = " Invoices 60 days overdue "

    assert "not canonical" in _rejected_fresh(snapshot, padded_reason)

    def invisible_note(document: dict) -> None:
        _active(document)["note"] = "Chased\u200b twice"

    assert _rejected_fresh(snapshot, invisible_note)

    def negative_exposure(document: dict) -> None:
        _active(document)["exposure_cents"] = -1

    assert _rejected_fresh(snapshot, negative_exposure)

    def missing_exposure(document: dict) -> None:
        del _active(document)["exposure_cents"]

    assert "exposure_cents is required" in _rejected_fresh(snapshot, missing_exposure)

    def second_active(document: dict) -> None:
        row = copy.deepcopy(_active(document))
        row["created_at"] = "2026-12-27T00:00:00Z"
        row["updated_at"] = "2026-12-27T00:00:00Z"
        row["reason"] = "Second hold, same customer"
        document["customer_credit_holds"].append(row)
        document["counts"]["customer_credit_holds"] += 1

    assert "already has active credit hold" in _rejected_fresh(snapshot, second_active)


def test_snapshot_ops27_release_guards(conn: sqlite3.Connection) -> None:
    seed_ops27(conn)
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
        row = next(r for r in document["customer_credit_holds"] if r["status"] == "released")
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_note"] = ""

    assert "released_at disagrees" in _rejected_fresh(snapshot, released_without_release)

    def release_disagrees(document: dict) -> None:
        row = next(r for r in document["customer_credit_holds"] if r["status"] == "released")
        row["released_at"] = "2027-01-01T00:00:00Z"

    assert "release stamps disagree" in _rejected_fresh(snapshot, release_disagrees)

    def lookalike_actor(document: dict) -> None:
        _active(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        _active(document)["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops27_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops27(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE customer_credit_holds")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["customer_credit_holds"] == []
    with pytest.raises(ValidationError, match="customer_credit_holds"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="customer_credit_holds"):
        transfer.export_csv(conn, "customer_credit_holds")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "customer_credit_hold_incoherent" not in names
    assert "customer_credit_hold_closed_customer" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "customer_credit_holds_alerts" not in checks


def test_ops27_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops27(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "customer_credit_hold_incoherent" not in names
    assert "customer_credit_hold_closed_customer" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["customer_credit_holds_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "customer_credit_holds")
    assert text.splitlines()[0].startswith("customer_code,reason,note,exposure_cents")
    assert "ACME,Invoices 60 days overdue,Chased twice,1250000,active" in text
    assert len(text.splitlines()) == 4

    # An active hold left on a closed customer needs attention.
    catalog.set_customer_status(conn, "ACME", "closed")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "customer_credit_hold_closed_customer" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["customer_credit_holds_alerts"]["status"] == "degraded"
    assert checks["customer_credit_holds_alerts"]["closed_customer_holds"] == 1

    # Corrupt the data the way hand edits could: a padded reason,
    # a second active hold, and one for a customer that is gone.
    conn.executescript(
        """
        UPDATE customer_credit_holds SET reason = ' Invoices 60 days overdue '
        WHERE reason = 'Invoices 60 days overdue';
        DROP INDEX idx_customer_credit_holds_active_identity;
        INSERT INTO customer_credit_holds (customer_code, reason, note,
            exposure_cents, status, created_at, created_by, updated_at,
            updated_by, released_at, released_by, release_note)
        VALUES ('BETA', 'Second active hold', '', 0, 'active',
            '2026-12-26T00:00:00Z', 'ops', '2026-12-26T00:00:00Z', 'ops',
            '', '', '');
        INSERT INTO customer_credit_holds (customer_code, reason, note,
            exposure_cents, status, created_at, created_by, updated_at,
            updated_by, released_at, released_by, release_note)
        VALUES ('GHOST', 'Ghost customer hold', '', 0, 'active',
            '2026-12-26T00:00:00Z', 'ops', '2026-12-26T00:00:00Z', 'ops',
            '', '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "customer_credit_hold_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded reason, the two-active pair, and the ghost customer.
    assert checks["customer_credit_holds_alerts"]["incoherent_holds"] == 3
