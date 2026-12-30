"""Backup creation/verification, guarded restore, and doctor findings."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline.errors import DatabaseError, ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def make_db(path: Path) -> sqlite3.Connection:
    conn = db_module.connect(path)
    conn.execute(
        "INSERT INTO customers (code, name, created_at) "
        "VALUES ('ACME', 'Acme', '2026-01-01T00:00:00Z')"
    )
    conn.commit()
    return conn


def customer_codes(path: Path) -> list[str]:
    conn = db_module.connect(path)
    try:
        return [str(row[0]) for row in conn.execute("SELECT code FROM customers ORDER BY code")]
    finally:
        conn.close()


def test_create_backup_writes_verified_copy_and_manifest(tmp_path: Path) -> None:
    conn = make_db(tmp_path / "warehouse.db")
    manifest = backup_module.create_backup(
        conn, directory=tmp_path / "backups", actor="sam", label="before audit!"
    )
    backup_path = Path(manifest["path"])
    assert backup_path.is_file()
    assert "before-audit" in backup_path.name
    assert manifest["schema_version"] == db_module.SCHEMA_VERSION
    assert manifest["table_counts"]["customers"] == 1
    assert len(manifest["sha256"]) == 64
    sidecar = json.loads(Path(manifest["manifest_path"]).read_text(encoding="utf-8"))
    assert sidecar["sha256"] == manifest["sha256"]
    assert customer_codes(backup_path) == ["ACME"]
    row = conn.execute("SELECT actor, action FROM audit_log").fetchone()
    assert tuple(row) == ("sam", "backup.create")
    conn.close()


def test_list_backups_newest_first_and_detects_tampering(tmp_path: Path) -> None:
    assert backup_module.list_backups(tmp_path / "missing") == []
    conn = make_db(tmp_path / "warehouse.db")
    first = backup_module.create_backup(conn, directory=tmp_path / "backups", label="one")
    backup_module.create_backup(conn, directory=tmp_path / "backups", label="two")
    conn.close()
    entries = backup_module.list_backups(tmp_path / "backups")
    assert len(entries) == 2
    assert all(entry["manifest_ok"] for entry in entries)
    Path(first["path"]).write_bytes(Path(first["path"]).read_bytes() + b"tamper")
    entries = backup_module.list_backups(tmp_path / "backups")
    tampered = [e for e in entries if e["path"] == first["path"]]
    assert tampered[0]["manifest_ok"] is False


def test_verify_database_file_problems(tmp_path: Path) -> None:
    missing = backup_module.verify_database_file(tmp_path / "nope.db")
    assert missing["ok"] is False
    assert "not found" in missing["problems"][0]
    junk = tmp_path / "junk.db"
    junk.write_text("this is not sqlite", encoding="utf-8")
    result = backup_module.verify_database_file(junk)
    assert result["ok"] is False
    assert result["problems"]


def test_restore_replaces_target_and_keeps_safety_copy(tmp_path: Path) -> None:
    target = tmp_path / "warehouse.db"
    conn = make_db(target)
    manifest = backup_module.create_backup(conn, directory=tmp_path / "backups")
    conn.execute(
        "INSERT INTO customers (code, name, created_at) "
        "VALUES ('BETA', 'Beta', '2026-01-02T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    assert customer_codes(target) == ["ACME", "BETA"]

    result = backup_module.restore_backup(manifest["path"], target, actor="sam")
    assert customer_codes(target) == ["ACME"]
    safety = Path(result["safety_copy"])
    assert safety.is_file()
    assert customer_codes(safety) == ["ACME", "BETA"]
    conn = db_module.connect(target)
    try:
        row = conn.execute("SELECT actor FROM audit_log WHERE action = 'backup.restore'").fetchone()
        assert row[0] == "sam"
    finally:
        conn.close()


def test_restore_refuses_corrupt_and_same_file(tmp_path: Path) -> None:
    target = tmp_path / "warehouse.db"
    conn = make_db(target)
    conn.close()
    junk = tmp_path / "junk.db"
    junk.write_text("nope", encoding="utf-8")
    with pytest.raises(DatabaseError, match="unverified"):
        backup_module.restore_backup(junk, target)
    with pytest.raises(ValidationError, match="same file"):
        backup_module.restore_backup(target, target)


def test_restore_refuses_newer_schema_backup(tmp_path: Path) -> None:
    future = tmp_path / "future.db"
    conn = make_db(future)
    conn.execute(
        "INSERT INTO schema_migrations (version, applied_at) VALUES (99, '2027-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    target = tmp_path / "warehouse.db"
    make_db(target).close()
    with pytest.raises(DatabaseError, match="newer than this Frostline"):
        backup_module.restore_backup(future, target)


def test_restore_refuses_to_downgrade_target(tmp_path: Path) -> None:
    target = tmp_path / "warehouse.db"
    conn = make_db(target)
    manifest = backup_module.create_backup(conn, directory=tmp_path / "backups")
    conn.execute(
        "INSERT INTO schema_migrations (version, applied_at) VALUES (99, '2027-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    with pytest.raises(DatabaseError, match="downgrade"):
        backup_module.restore_backup(manifest["path"], target)


def test_doctor_healthy_database(conn: sqlite3.Connection) -> None:
    result = backup_module.doctor(conn, now=NOW)
    assert result["ok"] is True
    assert result["findings"] == []
    assert result["schema_version"] == db_module.SCHEMA_VERSION


def test_doctor_reports_operational_findings(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli,
            target_milli, created_at) VALUES
            (1, 'FZ1', 'Freezer', 'freezer', -25000, -18000, -21000, '2026-01-01T00:00:00Z');
        INSERT INTO sensors (id, chamber_id, code, calibration_due_at, status, created_at) VALUES
            (1, 1, 'FZ1-S1', '2026-12-01', 'active', '2026-01-01T00:00:00Z');
        INSERT INTO excursions (chamber_id, sensor_id, started_at, peak_milli, direction,
            severity, status) VALUES
            (1, 1, '2026-12-24T00:00:00Z', -5000, 'above', 'critical', 'open');
        INSERT INTO locations (id, chamber_id, code, capacity_units, created_at) VALUES
            (1, 1, 'FZ1-A01', 10, '2026-01-01T00:00:00Z');
        INSERT INTO customers (id, code, name, status, created_at) VALUES
            (1, 'ACME', 'Acme', 'suspended', '2026-01-01T00:00:00Z');
        INSERT INTO products (id, customer_id, sku, name, created_at) VALUES
            (1, 1, 'PEAS', 'Peas', '2026-01-01T00:00:00Z');
        INSERT INTO lots (id, product_id, lot_code, expiry_date, status, created_at) VALUES
            (1, 1, 'LOT1', '2026-12-20', 'available', '2026-01-01T00:00:00Z');
        INSERT INTO stock (lot_id, location_id, qty_units, updated_at) VALUES
            (1, 1, 50, '2026-12-26T00:00:00Z');
        INSERT INTO orders (customer_id, reference, status, created_at) VALUES
            (1, 'ORD1', 'picking', '2026-12-20T00:00:00Z');
        INSERT INTO invoices (customer_id, number, status, due_at, subtotal_cents,
            tax_cents, total_cents, paid_cents, created_at) VALUES
            (1, 'INV1', 'issued', '2026-12-01', 1000, 100, 9999, 0, '2026-11-01T00:00:00Z');
        INSERT INTO receipts (customer_id, reference, status, expected_at, created_at) VALUES
            (1, 'REC1', 'expected', '2026-12-25T08:00:00Z', '2026-12-24T00:00:00Z');
        """
    )
    conn.commit()
    result = backup_module.doctor(conn, now=NOW)
    checks = {finding["check"]: finding for finding in result["findings"]}
    assert result["ok"] is False
    assert checks["critical_excursion_unresolved"]["severity"] == "error"
    assert checks["location_over_capacity"]["severity"] == "error"
    assert checks["invoice_total_mismatch"]["severity"] == "error"
    for warning in (
        "expired_lots_available",
        "excursion_open_over_24h",
        "sensor_silent_24h",
        "calibration_overdue",
        "invoice_past_due_unmarked",
        "order_stuck_picking",
        "open_orders_for_inactive_customer",
        "receipt_overdue",
    ):
        assert checks[warning]["severity"] == "warning", warning
    assert "FZ1-S1" in checks["sensor_silent_24h"]["message"]


def test_doctor_warnings_alone_are_ok(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO customers (id, code, name, created_at) "
        "VALUES (1, 'ACME', 'Acme', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, subtotal_cents, tax_cents, "
        "total_cents, paid_cents, created_at) VALUES "
        "(1, 'INV1', 'overdue', 1000, 0, 1000, 0, '2026-11-01T00:00:00Z')"
    )
    conn.commit()
    result = backup_module.doctor(conn, now=NOW)
    assert result["ok"] is True
    assert result["error_count"] == 0
    assert result["warning_count"] == 1


def test_verify_rejects_non_frostline_sqlite(tmp_path: Path) -> None:
    other = tmp_path / "other.db"
    conn = sqlite3.connect(other)
    conn.execute("CREATE TABLE things (id INTEGER)")
    conn.commit()
    conn.close()
    result = backup_module.verify_database_file(other)
    assert result["ok"] is False
    assert any("schema_migrations" in problem for problem in result["problems"])


def test_list_backups_tolerates_corrupt_manifest(tmp_path: Path) -> None:
    conn = make_db(tmp_path / "warehouse.db")
    manifest = backup_module.create_backup(conn, directory=tmp_path / "backups")
    conn.close()
    Path(manifest["manifest_path"]).write_text("{not json", encoding="utf-8")
    (entry,) = backup_module.list_backups(tmp_path / "backups")
    assert entry["manifest_ok"] is False
    assert entry["schema_version"] is None


def test_doctor_flags_schema_version_drift(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO schema_migrations (version, applied_at) VALUES (99, '2027-01-01T00:00:00Z')"
    )
    conn.commit()
    result = backup_module.doctor(conn, now=NOW)
    checks = {finding["check"]: finding for finding in result["findings"]}
    assert checks["schema_version"]["severity"] == "error"
    assert result["ok"] is False


def test_parse_moment() -> None:
    assert backup_module.parse_moment("2026-12-26T12:00:00Z") == NOW
