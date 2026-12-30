"""Adversarial review of snapshot import (round 28).

The interchange suites pin row-level guards entity by entity; this
file attacks the import frame itself: the file reader, the document
envelope, the actor, and the per-row transaction bookkeeping. A
hostile or corrupt document must fail typed and whole, never
half-apply, silently drop a section, or store a spoofed identity.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from frostline import interchange
from frostline.errors import ValidationError
from frostline.interchange_import import _Importer

STAMP = "2026-12-26T00:00:00Z"


def document(**overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "format": "frostline-snapshot",
        "schema_version": 25,
        "sites": [{"code": "NORTH", "name": "North", "timezone": "UTC"}],
    }
    doc.update(overrides)
    return doc


def test_duplicate_json_keys_refused(conn: sqlite3.Connection, tmp_path: Path) -> None:
    # A repeated section key must not silently discard the first
    # copy: the file on disk and the document imported would differ.
    path = tmp_path / "snapshot.json"
    path.write_text(
        '{"format": "frostline-snapshot", "schema_version": 25,'
        ' "sites": [{"code": "SOUTH", "name": "South", "timezone": "UTC"}],'
        ' "sites": []}',
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="duplicate"):
        interchange.import_snapshot_file(conn, path)
    assert conn.execute("SELECT COUNT(*) FROM sites").fetchone()[0] == 0


def test_non_utf8_and_non_json_constants_refused(conn: sqlite3.Connection, tmp_path: Path) -> None:
    path = tmp_path / "snapshot.json"
    path.write_bytes(b"\xff\xfe{}")
    with pytest.raises(ValidationError, match="UTF-8"):
        interchange.import_snapshot_file(conn, path)
    # NaN/Infinity are not JSON; Python's parser accepts them by
    # default and they would land as floats no exporter produced.
    path.write_text(
        '{"format": "frostline-snapshot", "schema_version": 25, "exported_at": NaN}',
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="not valid JSON"):
        interchange.import_snapshot_file(conn, path)


def test_caller_document_not_mutated(conn: sqlite3.Connection) -> None:
    doc = document()
    summary = interchange.import_snapshot(conn, doc)
    assert summary["applied"] is True
    assert set(doc) == {"format", "schema_version", "sites"}


def test_exported_at_must_be_a_timestamp(conn: sqlite3.Connection) -> None:
    for bad in ({"x": 1}, 42, "not a time", ""):
        with pytest.raises(ValidationError, match="exported_at"):
            interchange.import_snapshot(conn, document(exported_at=bad))
    summary = interchange.import_snapshot(conn, document(exported_at=STAMP))
    assert summary["applied"] is True


def test_actor_judged_before_any_write(conn: sqlite3.Connection) -> None:
    # Bidi/lookalike actors spoof the audit identity; an over-long
    # or non-text actor must fail before rows land, not after.
    for actor in ("\u202eevil", "\u212aevin", "x" * 81, 42):
        with pytest.raises(ValidationError, match="actor"):
            interchange.import_snapshot(conn, document(), actor=actor)  # type: ignore[arg-type]
        assert conn.execute("SELECT COUNT(*) FROM sites").fetchone()[0] == 0
    # Even a dry run judges the actor it would record.
    with pytest.raises(ValidationError, match="actor"):
        interchange.import_snapshot(conn, document(), dry_run=True, actor="\u202eevil")
    summary = interchange.import_snapshot(conn, document(), actor="خالد")
    assert summary["applied"] is True
    actors = [row[0] for row in conn.execute("SELECT actor FROM audit_log")]
    assert actors == ["خالد"]


def test_dry_run_must_be_a_bool(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="dry_run"):
        interchange.import_snapshot(conn, document(), dry_run="no")  # type: ignore[arg-type]
    assert conn.execute("SELECT COUNT(*) FROM sites").fetchone()[0] == 0


def test_flag_float_refused(conn: sqlite3.Connection) -> None:
    # 1.0 is not a 0/1 flag an exporter wrote; _int already refuses
    # floats, and the flag helper must tell the same story.
    doc = document(
        sites=[],
        holidays=[
            {
                "holiday_date": "2026-12-25",
                "name": "Christmas Day",
                "site_code": "",
                "recurring": 1.0,
                "note": "",
                "created_at": STAMP,
                "created_by": "ops",
                "updated_at": STAMP,
                "updated_by": "ops",
            }
        ],
    )
    summary = interchange.import_snapshot(conn, doc)
    assert summary["applied"] is False
    assert "recurring" in summary["errors"][0]["error"]


def test_failed_row_rolls_back_importer_state(conn: sqlite3.Connection) -> None:
    # The per-row savepoint rolls the database back; the counts and
    # created-key registry must roll back with it, or a later child
    # row could claim a parent this import never actually created.
    importer = _Importer(conn, on_conflict="skip", actor="ops")

    def handle(row: dict[str, Any]) -> None:
        importer.upsert(
            "sites",
            "NORTH",
            None,
            insert_sql=(
                "INSERT INTO sites (code, name, timezone, city, country, status, "
                "created_at) VALUES (?, ?, ?, '', '', 'active', ?)"
            ),
            insert_params=("NORTH", "North", "UTC", STAMP),
            update_sql="UPDATE sites SET name = ? WHERE id = ?",
            update_params=("North", None),
        )
        raise ValidationError("late failure")

    importer._each("sites", [{}], handle)
    assert conn.execute("SELECT COUNT(*) FROM sites").fetchone()[0] == 0
    assert importer.counts["sites"] == {"created": 0, "updated": 0, "skipped": 0}
    assert not importer.was_created("sites", "NORTH")
    assert importer.errors[0]["error"] == "late failure"
