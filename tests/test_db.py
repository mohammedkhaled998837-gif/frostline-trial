import sqlite3
from pathlib import Path

import pytest

from frostline import audit
from frostline import db as db_module
from frostline.errors import DatabaseError


def test_connect_creates_schema(conn: sqlite3.Connection) -> None:
    assert db_module.schema_version(conn) == db_module.SCHEMA_VERSION
    counts = db_module.table_counts(conn)
    for table in ("chambers", "sensors", "lots", "stock", "orders", "invoices", "audit_log"):
        assert counts[table] == 0
    assert db_module.integrity_check(conn) == []


def test_connect_creates_parent_directories(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "warehouse.db"
    connection = db_module.connect(path)
    connection.close()
    assert path.exists()


def test_foreign_keys_enforced(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO sensors (chamber_id, code, created_at) VALUES (999, 'S1', 'now')")


def test_transaction_rolls_back_on_error(conn: sqlite3.Connection) -> None:
    with pytest.raises(RuntimeError), db_module.transaction(conn):
        conn.execute("INSERT INTO settings (key, value) VALUES ('site', 'north')")
        raise RuntimeError("boom")
    assert db_module.get_setting(conn, "site") == ""


def test_settings_round_trip(conn: sqlite3.Connection) -> None:
    assert db_module.get_setting(conn, "missing", "fallback") == "fallback"
    db_module.set_setting(conn, "site_name", "North Depot")
    db_module.set_setting(conn, "site_name", "South Depot")
    assert db_module.get_setting(conn, "site_name") == "South Depot"


def test_newer_schema_refused(tmp_path: Path) -> None:
    path = tmp_path / "future.db"
    connection = db_module.connect(path)
    connection.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (99, 'now')")
    connection.commit()
    connection.close()
    with pytest.raises(DatabaseError, match="newer"):
        db_module.connect(path)


def test_audit_record_and_recent(conn: sqlite3.Connection) -> None:
    with db_module.transaction(conn):
        audit.record(
            conn,
            actor="sam",
            action="chamber.create",
            entity="chamber",
            entity_id=1,
            detail={"code": "FZ-01"},
        )
        audit.record(
            conn,
            actor=None,
            action="chamber.update",
            entity="chamber",
            entity_id=1,
            detail="renamed",
        )
    entries = audit.recent(conn, entity="chamber", entity_id=1)
    assert [entry["action"] for entry in entries] == ["chamber.update", "chamber.create"]
    assert entries[0]["actor"] == "operator"
    assert entries[1]["detail"] == '{"code":"FZ-01"}'
