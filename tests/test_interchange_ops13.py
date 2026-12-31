"""Snapshot v18 completeness: api keys and retention."""

from __future__ import annotations

import copy
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import desk_day
from frostline import api_keys, interchange, observability, retention, transfer
from frostline import backup as backup_module
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.timeutil import format_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
ENTITIES = ("api_keys", "retention_policies", "retention_sweeps")
PLAINTEXTS: dict[str, str] = {}


def seed_ops13(conn: sqlite3.Connection) -> None:
    sync = api_keys.create_key(
        conn, "wms-sync", scopes=("write", "read"), valid_days=365, actor="ops"
    )
    PLAINTEXTS["wms-sync"] = sync["api_key"]
    soon = format_ts(desk_day.now() + timedelta(hours=1))
    assert api_keys.verify_key(conn, sync["api_key"], scope="write", at=soon)["ok"] is True
    legacy = api_keys.create_key(conn, "legacy-edi", scopes=("admin",), actor="lee")
    PLAINTEXTS["legacy-edi"] = legacy["api_key"]
    api_keys.revoke_key(conn, legacy["id"], reason="replaced", actor="lee")
    expiring = api_keys.create_key(
        conn, "nightly-reports", scopes=("read",), valid_days=10, actor="ops"
    )
    PLAINTEXTS["nightly-reports"] = expiring["api_key"]

    retention.set_policy(
        conn, target="portal_access_log", retain_days=30, at="2026-10-15T09:00:00Z", actor="ops"
    )
    retention.set_policy(
        conn,
        target="webhook_delivery_attempts",
        retain_days=90,
        at="2026-10-15T09:00:00Z",
        actor="ops",
    )
    retention.set_policy(
        conn, target="readings", retain_days=365, at="2026-10-15T09:00:00Z", actor="ops"
    )
    retention.pause_policy(conn, "readings", at="2026-10-16T09:00:00Z", actor="ops")
    conn.executemany(
        "INSERT INTO portal_access_log (token_id, customer_id, scope, "
        "resource, outcome, reason, accessed_at) VALUES (NULL, NULL, "
        "'invoices', '', 'denied', 'unknown_token', ?)",
        [("2026-10-01T08:00:00Z",), ("2026-10-02T08:00:00Z",), ("2026-11-20T08:00:00Z",)],
    )
    conn.commit()
    swept = retention.sweep(
        conn, target="portal_access_log", at="2026-12-01T09:00:00Z", actor="ops"
    )
    assert swept["total_deleted"] == 2
    retention.sweep(
        conn, target="webhook_delivery_attempts", at="2026-12-01T09:05:00Z", actor="ops"
    )


def test_snapshot_v18_round_trip_ops13(conn: sqlite3.Connection) -> None:
    seed_ops13(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["api_keys"] == 3
    assert snapshot["counts"]["retention_policies"] == 3
    assert snapshot["counts"]["retention_sweeps"] == 2
    dumped = json.dumps(snapshot)
    for plaintext in PLAINTEXTS.values():
        assert plaintext not in dumped
    assert "key_hash" not in dumped
    sync = next(r for r in snapshot["api_keys"] if r["name"] == "wms-sync")
    assert sync["scopes"] == "read,write"
    assert sync["usage_count"] == 1
    assert sync["status"] == "active"

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["api_keys"]["created"] == 3
        assert summary["counts"]["retention_policies"]["created"] == 3
        assert summary["counts"]["retention_sweeps"]["created"] == 2

        restored = interchange.export_snapshot(fresh)
        for entity in ENTITIES:
            assert restored[entity] == snapshot[entity], entity

        # The credential itself did not travel: the plaintext is
        # unknown on the restored database, under a marker hash.
        denied = api_keys.verify_key(fresh, PLAINTEXTS["wms-sync"], scope="read")
        assert denied["ok"] is False
        assert denied["reason"] == "unknown_key"
        marker = fresh.execute("SELECT key_hash FROM api_keys WHERE name = 'wms-sync'").fetchone()[
            0
        ]
        assert str(marker).startswith("snapshot-restored-")
        report = backup_module.doctor(fresh, now=NOW)
        names = {finding["check"] for finding in report["findings"]}
        assert "api_key_credential_not_restored" in names
        assert "api_key_incoherent" not in names
        assert "retention_incoherent" not in names

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["api_keys"]["updated"] == 3
        assert converged["counts"]["retention_policies"]["updated"] == 3
        assert converged["counts"]["retention_sweeps"]["updated"] == 2

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["api_keys"]["skipped"] == 3
        assert skipped["counts"]["retention_sweeps"]["skipped"] == 2
    finally:
        fresh.close()

    # Reconciling against the origin never kills the live key.
    reconciled = interchange.import_snapshot(conn, snapshot, on_conflict="update")
    assert reconciled["applied"] is True, reconciled["errors"]
    assert api_keys.verify_key(conn, PLAINTEXTS["wms-sync"], scope="read")["ok"] is True


def test_snapshot_v17_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 17,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    for entity in ENTITIES:
        assert summary["counts"][entity]["created"] == 0


def _rejected(conn: sqlite3.Connection, snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is False
    return " ".join(error["error"] for error in summary["errors"])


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


def test_snapshot_ops13_api_key_guards(conn: sqlite3.Connection) -> None:
    seed_ops13(conn)
    snapshot = interchange.export_snapshot(conn)

    def smuggled_hash(document: dict) -> None:
        document["api_keys"][0]["key_hash"] = "a" * 64

    assert "credential material" in _rejected_fresh(snapshot, smuggled_hash)

    def lookalike_name(document: dict) -> None:
        document["api_keys"][0]["name"] = "flk_AbCd1234EfGh5678"

    assert "credential material" in _rejected_fresh(snapshot, lookalike_name)

    def unsorted_scopes(document: dict) -> None:
        row = next(r for r in document["api_keys"] if r["name"] == "wms-sync")
        row["scopes"] = "write,read"

    assert "hierarchy order" in _rejected_fresh(snapshot, unsorted_scopes)

    def born_expired(document: dict) -> None:
        row = next(r for r in document["api_keys"] if r["name"] == "wms-sync")
        row["expires_at"] = row["created_at"]

    assert "born expired" in _rejected_fresh(snapshot, born_expired)

    def usage_mismatch(document: dict) -> None:
        row = next(r for r in document["api_keys"] if r["name"] == "wms-sync")
        row["usage_count"] = 0

    assert "usage evidence" in _rejected_fresh(snapshot, usage_mismatch)

    def revive_revoked(document: dict) -> None:
        row = next(r for r in document["api_keys"] if r["name"] == "legacy-edi")
        row["status"] = "active"
        row["revoked_at"] = ""
        row["revoked_by"] = ""
        row["revoke_reason"] = ""

    assert "revoked" in _rejected(conn, snapshot, revive_revoked)


def test_snapshot_ops13_retention_guards(conn: sqlite3.Connection) -> None:
    seed_ops13(conn)
    snapshot = interchange.export_snapshot(conn)

    def readings_sweep(document: dict) -> None:
        document["retention_sweeps"].append(
            {
                "target": "readings",
                "cutoff_at": "2025-12-01T09:00:00Z",
                "retain_days": 365,
                "rows_deleted": 5,
                "batches": 1,
                "note": "",
                "swept_at": "2026-12-01T09:00:00Z",
                "swept_by": "ops",
            }
        )
        document["counts"]["retention_sweeps"] += 1

    assert "archive-counts" in _rejected_fresh(snapshot, readings_sweep)

    def cutoff_mismatch(document: dict) -> None:
        row = next(r for r in document["retention_sweeps"] if r["target"] == "portal_access_log")
        row["cutoff_at"] = "2026-10-01T09:00:00Z"

    assert "cutoff" in _rejected_fresh(snapshot, cutoff_mismatch)

    def batch_arithmetic(document: dict) -> None:
        row = next(r for r in document["retention_sweeps"] if r["target"] == "portal_access_log")
        row["batches"] = 5

    assert "batch" in _rejected_fresh(snapshot, batch_arithmetic)

    def missing_policy(document: dict) -> None:
        document["retention_policies"] = [
            r for r in document["retention_policies"] if r["target"] != "webhook_delivery_attempts"
        ]
        document["counts"]["retention_policies"] -= 1

    assert "retention policy" in _rejected_fresh(snapshot, missing_policy)


def test_snapshot_ops13_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops13(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in ("retention_sweeps", "retention_policies", "api_keys"):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    for entity in ENTITIES:
        assert exported[entity] == []
    with pytest.raises(ValidationError, match="api_keys"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="api_keys"):
        transfer.export_csv(conn, "api_keys")


def test_ops13_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops13(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "api_key_incoherent" not in names
    assert "api_key_credential_not_restored" not in names
    assert "retention_incoherent" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["api_keys_alerts"]["status"] == "degraded"
    assert checks["api_keys_alerts"]["expiring_keys"] == 1
    assert checks["retention_alerts"]["status"] == "ok"

    for entity in ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
        for plaintext in PLAINTEXTS.values():
            assert plaintext not in text
    keys_csv = transfer.export_csv(conn, "api_keys")
    assert "key_hash" not in keys_csv.splitlines()[0]
    assert "wms-sync" in keys_csv
    sweeps_csv = transfer.export_csv(conn, "retention_sweeps")
    assert "portal_access_log,2026-11-01T09:00:00Z,30,2,1" in sweeps_csv

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE api_keys SET usage_count = 0 WHERE name = 'wms-sync';
        UPDATE retention_sweeps SET rows_deleted = 99999
            WHERE target = 'portal_access_log';
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "api_key_incoherent" in names
    assert "retention_incoherent" in names


def test_doctor_portal_usage_exempts_swept_days(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO customers (code, name, status, created_at) "
        "VALUES ('ACME', 'Acme', 'active', '2026-09-01T08:00:00Z')"
    )
    customer_id = conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()[0]
    conn.execute(
        "INSERT INTO portal_tokens (customer_id, label, token_prefix, "
        "token_hash, scopes, status, daily_limit, created_at, created_by) "
        "VALUES (?, 'AP', 'flp_AbCd1234', ?, 'invoices', 'active', 1000, "
        "'2026-09-01T08:00:00Z', 'ops')",
        (customer_id, "a" * 64),
    )
    token_id = conn.execute("SELECT id FROM portal_tokens").fetchone()[0]
    conn.execute(
        "INSERT INTO portal_token_usage (token_id, usage_date, request_count) "
        "VALUES (?, '2026-10-01', 1)",
        (token_id,),
    )
    conn.execute(
        "INSERT INTO portal_access_log (token_id, customer_id, scope, "
        "resource, outcome, reason, accessed_at) VALUES (?, ?, "
        "'invoices', '', 'granted', '', '2026-10-01T08:00:00Z')",
        (token_id, customer_id),
    )
    conn.commit()
    retention.set_policy(
        conn, target="portal_access_log", retain_days=30, at="2026-10-15T09:00:00Z", actor="ops"
    )
    swept = retention.sweep(
        conn, target="portal_access_log", at="2026-12-01T09:00:00Z", actor="ops"
    )
    assert swept["total_deleted"] == 1
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "portal_token_incoherent" not in names

    # The cutoff day itself is only partly swept, so a usage
    # counter for that day must still reconcile.
    conn.execute(
        "INSERT INTO portal_token_usage (token_id, usage_date, request_count) "
        "VALUES (?, '2026-11-01', 1)",
        (token_id,),
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "portal_token_incoherent" in names
