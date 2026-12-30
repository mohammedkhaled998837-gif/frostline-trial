"""CLI tests for the audit group, driven through frostline.cli.main."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli_helpers import run
from frostline import audit
from frostline import db as db_module
from frostline.commands_audit import GROUP_NAME
from test_audit_query import record_at


@pytest.fixture()
def seeded_db(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    record_at(conn, "2026-12-20T08:00:00Z", actor="ops-alice", action="order.create")
    record_at(
        conn,
        "2026-12-20T09:00:00Z",
        actor="ops-bob",
        action="order.ship",
        detail={"api_token": "sekrit-value"},
    )
    record_at(
        conn,
        "2026-12-21T10:00:00Z",
        actor="qa-carol",
        action="quality.inspection.complete",
        entity="inspection",
        entity_id="7",
    )
    conn.close()
    return str(path)


def test_list_json_and_human(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = run(seeded_db, GROUP_NAME, "list", "--actor-prefix", "ops-", "--json")
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total_matching"] == 2
    assert payload["entries"][0]["action"] == "order.ship"
    assert payload["entries"][0]["detail"] == {"api_token": "***"}

    code = run(seeded_db, GROUP_NAME, "list", "--oldest-first")
    assert code == 0
    out = capsys.readouterr().out
    assert "3 of 3 matching entries" in out
    assert "ops-alice" in out


def test_show_and_missing(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = run(seeded_db, GROUP_NAME, "show", "1", "--json")
    assert code == 0
    assert json.loads(capsys.readouterr().out)["actor"] == "ops-alice"
    code = run(seeded_db, GROUP_NAME, "show", "999")
    assert code == 3  # NotFoundError


def test_export_csv_file(
    seeded_db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "out" / "audit.csv"
    code = run(seeded_db, GROUP_NAME, "export", str(target), "--json")
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["rows"] == 3
    text = target.read_text(encoding="utf-8")
    assert "sekrit-value" not in text
    # Second export to the same path is refused without --overwrite.
    code = run(seeded_db, GROUP_NAME, "export", str(target))
    assert code == 4  # ConflictError
    code = run(seeded_db, GROUP_NAME, "export", str(target), "--overwrite")
    assert code == 0


def test_summary_retention_integrity(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = run(seeded_db, GROUP_NAME, "summary", "--json")
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total_entries"] == 3
    assert payload["busiest_actors"][0]["entries"] == 1

    code = run(
        seeded_db,
        GROUP_NAME,
        "retention",
        "--retention-days",
        "365",
        "--now",
        "2026-12-27T00:00:00Z",
        "--json",
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["beyond_horizon"] == 0
    assert payload["deletion"] == "not_performed"

    code = run(seeded_db, GROUP_NAME, "retention", "--now", "2026-12-27T00:00:00Z")
    assert code == 0
    assert "age buckets" in capsys.readouterr().out

    code = run(seeded_db, GROUP_NAME, "integrity", "--now", "2026-12-27T00:00:00Z", "--json")
    assert code == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_integrity_problems_exit_1(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    conn = db_module.connect(seeded_db)
    conn.execute("DELETE FROM audit_log WHERE id = 2")
    conn.commit()
    conn.close()
    code = run(seeded_db, GROUP_NAME, "integrity", "--now", "2026-12-27T00:00:00Z")
    assert code == 1
    out = capsys.readouterr().out
    assert "PROBLEMS FOUND" in out
    assert "missing_ids" in out


def test_audit_group_registered_once(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    # The audit group lives in commands_audit only; list returns the
    # paged envelope with total_matching.
    code = run(seeded_db, "audit", "list", "--json")
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total_matching"] == 3
    assert len(payload["entries"]) == 3
    # Seeding through the public record path also lands in the trail.
    conn = db_module.connect(seeded_db)
    audit.record(conn, actor="ops-alice", action="order.create", entity="order")
    conn.commit()
    conn.close()
