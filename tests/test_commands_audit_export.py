"""CLI tests for the audit chain subgroup, driven through frostline.cli.main."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli_helpers import run
from frostline import db as db_module
from test_audit_query import record_at


@pytest.fixture()
def seeded_db(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    record_at(conn, "2026-12-20T08:00:00Z", actor="ops-alice", action="order.create")
    record_at(conn, "2026-12-20T09:00:00Z", actor="ops-bob", action="order.ship")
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


def test_chain_export_and_verify(
    seeded_db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "audit.jsonl"
    code = run(seeded_db, "audit", "chain", "export", str(target), "--json")
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["records"] == 3
    assert payload["format"] == "jsonl-chain"

    code = run(seeded_db, "audit", "chain", "verify", str(target), "--json")
    assert code == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    code = run(seeded_db, "audit", "chain", "verify", str(target), "--against-db")
    assert code == 0
    assert "audit chain: ok (3 records)" in capsys.readouterr().out

    # Re-export without --overwrite is a conflict (exit 4).
    code = run(seeded_db, "audit", "chain", "export", str(target))
    assert code == 4
    capsys.readouterr()


def test_chain_verify_broken_exits_one(
    seeded_db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "audit.jsonl"
    assert run(seeded_db, "audit", "chain", "export", str(target)) == 0
    capsys.readouterr()
    lines = target.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[1])
    record["actor"] = "mallory"
    lines[1] = json.dumps(record, sort_keys=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")

    code = run(seeded_db, "audit", "chain", "verify", str(target))
    assert code == 1
    out = capsys.readouterr().out
    assert "CHAIN BROKEN" in out
    assert "hash mismatch" in out


def test_chain_summary(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = run(seeded_db, "audit", "chain", "summary", "--actor-prefix", "ops-", "--json")
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total_entries"] == 2
    assert {row["action"] for row in payload["by_action"]} == {
        "order.create",
        "order.ship",
    }

    code = run(seeded_db, "audit", "chain", "summary")
    assert code == 0
    out = capsys.readouterr().out
    assert "by action" in out
    assert "order.create" in out


def test_audit_group_leaves_unshadowed(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    # The chain subgroup shares the audit group; existing leaves still work.
    code = run(seeded_db, "audit", "list", "--json")
    assert code == 0
    assert json.loads(capsys.readouterr().out)["total_matching"] == 3
