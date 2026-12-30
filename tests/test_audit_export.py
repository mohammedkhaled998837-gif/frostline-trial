"""Service tests for the hash-chained audit export and its verification."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from frostline import audit_export
from frostline.errors import ConflictError, ValidationError
from test_audit_query import record_at


@pytest.fixture()
def seeded(conn: sqlite3.Connection) -> sqlite3.Connection:
    record_at(conn, "2026-12-20T08:00:00Z", actor="ops-alice", action="order.create")
    record_at(
        conn,
        "2026-12-20T09:00:00Z",
        actor="ops-bob",
        action="order.ship",
        detail={"units": 12, "api_token": "sekrit-value"},
    )
    record_at(
        conn,
        "2026-12-21T10:00:00Z",
        actor="qa-carol",
        action="quality.inspection.complete",
        entity="inspection",
        entity_id="7",
        detail="passed",
    )
    return conn


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _rewrite(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_export_chain_round_trip(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "audit.jsonl"
    result = audit_export.export_chain(seeded, target)
    assert result["records"] == 3
    assert result["total_matching"] == 3
    assert result["truncated"] is False
    assert len(result["head_hash"]) == 64

    lines = _lines(target)
    manifest = json.loads(lines[0])
    assert manifest["type"] == "frostline.audit_chain"
    assert manifest["genesis"] == "0" * 64
    first = json.loads(lines[1])
    assert first["seq"] == 1
    assert first["prev_hash"] == "0" * 64
    second = json.loads(lines[2])
    assert second["prev_hash"] == first["hash"]
    # Secrets are redacted before hashing, so they never reach the file.
    assert "sekrit-value" not in target.read_text(encoding="utf-8")
    assert second["detail"] == {"api_token": "***", "units": 12}
    trailer = json.loads(lines[-1])
    assert trailer == {
        "type": "trailer",
        "records": 3,
        "total_matching": 3,
        "truncated": False,
        "head_hash": result["head_hash"],
    }

    verified = audit_export.verify_chain(target)
    assert verified["ok"] is True
    assert verified["records"] == 3
    assert verified["problems"] == []
    assert audit_export.verify_chain(target, conn=seeded)["ok"] is True


def test_export_chain_filters_and_limit(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "ops.jsonl"
    result = audit_export.export_chain(seeded, target, actor_prefix="ops-", limit=1)
    assert result["records"] == 1
    assert result["total_matching"] == 2
    assert result["truncated"] is True
    assert audit_export.verify_chain(target)["ok"] is True

    by_entity = tmp_path / "inspection.jsonl"
    audit_export.export_chain(seeded, by_entity, entity="inspection")
    record = json.loads(_lines(by_entity)[1])
    assert record["action"] == "quality.inspection.complete"

    window = tmp_path / "window.jsonl"
    result = audit_export.export_chain(seeded, window, since="2026-12-21", until="2026-12-21")
    assert result["records"] == 1


def test_export_chain_empty(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "empty.jsonl"
    result = audit_export.export_chain(seeded, target, actor="nobody")
    assert result["records"] == 0
    assert result["head_hash"] == "0" * 64
    verified = audit_export.verify_chain(target)
    assert verified["ok"] is True
    assert verified["records"] == 0


def test_export_chain_refusals(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "audit.jsonl"
    audit_export.export_chain(seeded, target)
    with pytest.raises(ConflictError, match="already exists"):
        audit_export.export_chain(seeded, target)
    audit_export.export_chain(seeded, target, overwrite=True)
    with pytest.raises(ConflictError, match="directory"):
        audit_export.export_chain(seeded, tmp_path)
    link = tmp_path / "link.jsonl"
    link.symlink_to(target)
    with pytest.raises(ConflictError, match="symlink"):
        audit_export.export_chain(seeded, link, overwrite=True)
    with pytest.raises(ValidationError):
        audit_export.export_chain(seeded, tmp_path / "x.jsonl", limit=0)
    with pytest.raises(ValidationError, match="either actor or actor_prefix"):
        audit_export.export_chain(
            seeded, tmp_path / "y.jsonl", actor="ops-alice", actor_prefix="ops-"
        )


def test_verify_detects_altered_record(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "audit.jsonl"
    audit_export.export_chain(seeded, target)
    lines = _lines(target)
    record = json.loads(lines[2])
    record["actor"] = "mallory"
    lines[2] = json.dumps(record, sort_keys=True)
    _rewrite(target, lines)
    verified = audit_export.verify_chain(target)
    assert verified["ok"] is False
    assert any(p["line"] == 3 and "hash mismatch" in p["problem"] for p in verified["problems"])


def test_verify_detects_deleted_and_reordered_records(
    seeded: sqlite3.Connection, tmp_path: Path
) -> None:
    target = tmp_path / "audit.jsonl"
    audit_export.export_chain(seeded, target)
    lines = _lines(target)
    _rewrite(target, [lines[0], lines[1], lines[3], lines[4]])
    verified = audit_export.verify_chain(target)
    assert verified["ok"] is False
    problems = " ".join(p["problem"] for p in verified["problems"])
    assert "seq gap" in problems
    assert "prev_hash" in problems

    audit_export.export_chain(seeded, target, overwrite=True)
    lines = _lines(target)
    lines[1], lines[2] = lines[2], lines[1]
    _rewrite(target, lines)
    verified = audit_export.verify_chain(target)
    assert verified["ok"] is False
    assert any("not increasing" in p["problem"] for p in verified["problems"])


def test_verify_detects_truncation_and_append(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "audit.jsonl"
    audit_export.export_chain(seeded, target)
    lines = _lines(target)
    _rewrite(target, lines[:-1])
    verified = audit_export.verify_chain(target)
    assert verified["ok"] is False
    assert any("missing trailer" in p["problem"] for p in verified["problems"])

    _rewrite(target, [*lines, lines[1]])
    verified = audit_export.verify_chain(target)
    assert verified["ok"] is False
    problems = " ".join(p["problem"] for p in verified["problems"])
    assert "trailer is not the last line" in problems
    assert "record after trailer" in problems


def test_verify_rejects_garbage_and_missing(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "junk.jsonl"
    target.write_text("not json\n[1, 2]\n", encoding="utf-8")
    verified = audit_export.verify_chain(target)
    assert verified["ok"] is False
    problems = " ".join(p["problem"] for p in verified["problems"])
    assert "not valid JSON" in problems
    assert "missing trailer" in problems

    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert audit_export.verify_chain(empty)["ok"] is False

    with pytest.raises(ConflictError, match="does not exist"):
        audit_export.verify_chain(tmp_path / "nope.jsonl")


def test_verify_against_database_catches_row_edits(
    seeded: sqlite3.Connection, tmp_path: Path
) -> None:
    target = tmp_path / "audit.jsonl"
    audit_export.export_chain(seeded, target)
    seeded.execute("UPDATE audit_log SET actor = 'mallory' WHERE id = 2")
    seeded.commit()
    # The file alone is still internally consistent...
    assert audit_export.verify_chain(target)["ok"] is True
    # ...but it no longer matches the database it came from.
    verified = audit_export.verify_chain(target, conn=seeded)
    assert verified["ok"] is False
    assert any("database_mismatch" in p["problem"] for p in verified["problems"])

    seeded.execute("DELETE FROM audit_log WHERE id = 2")
    seeded.commit()
    verified = audit_export.verify_chain(target, conn=seeded)
    assert any("row is gone" in p["problem"] for p in verified["problems"])


def test_summary_by_action(seeded: sqlite3.Connection) -> None:
    result = audit_export.summary_by_action(seeded)
    assert result["total_entries"] == 3
    assert result["first_at"] == "2026-12-20T08:00:00Z"
    assert result["last_at"] == "2026-12-21T10:00:00Z"
    assert {row["action"] for row in result["by_action"]} == {
        "order.create",
        "order.ship",
        "quality.inspection.complete",
    }
    assert result["by_entity"][0] == {"entity": "order", "entries": 2}

    scoped = audit_export.summary_by_action(seeded, actor_prefix="ops-")
    assert scoped["total_entries"] == 2
    assert {row["actor"] for row in scoped["by_actor"]} == {"ops-alice", "ops-bob"}

    empty = audit_export.summary_by_action(seeded, actor="nobody")
    assert empty["total_entries"] == 0
    assert empty["first_at"] is None
    assert empty["by_action"] == []
