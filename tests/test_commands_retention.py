"""CLI tests for the ``retention`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.retention_schema import apply_retention_schema

NOW = "2026-12-26T00:00:00Z"
OLD = "2026-09-26T23:59:59Z"


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_retention_schema(conn)
    for _ in range(3):
        conn.execute(
            "INSERT INTO portal_access_log (scope, outcome, accessed_at) "
            "VALUES ('invoices', 'granted', ?)",
            (OLD,),
        )
    conn.execute(
        "INSERT INTO portal_access_log (scope, outcome, accessed_at) "
        "VALUES ('invoices', 'granted', ?)",
        (NOW,),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_retention_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    listed = run_json(db_path, capsys, "retention", "list", "--at", NOW)
    assert [entry["target"] for entry in listed] == [
        "portal_access_log",
        "webhook_delivery_attempts",
        "readings",
    ]
    assert listed[0]["total_rows"] == 4
    assert listed[0]["configured"] is False

    created = run_json(
        db_path,
        capsys,
        "retention",
        "set",
        "portal_access_log",
        "--days",
        "90",
        "--note",
        "security review",
        "--at",
        NOW,
    )
    assert created["status"] == "active"
    assert created["retain_days"] == 90

    preview = run_json(db_path, capsys, "retention", "preview", "--at", NOW)
    assert preview["dry_run"] is True
    assert preview["total_eligible_deletable"] == 3

    swept = run_json(
        db_path,
        capsys,
        "retention",
        "sweep",
        "--batch-size",
        "2",
        "--note",
        "quarterly",
        "--at",
        NOW,
    )
    assert swept["total_deleted"] == 3
    assert swept["targets"][0]["batches"] == 2

    ledger = run_json(db_path, capsys, "retention", "sweeps")
    assert len(ledger) == 1
    assert ledger[0]["rows_deleted"] == 3
    assert ledger[0]["note"] == "quarterly"

    shown = run_json(db_path, capsys, "retention", "show", "portal_access_log")
    assert shown["configured"] is True
    paused = run_json(db_path, capsys, "retention", "pause", "portal_access_log")
    assert paused["status"] == "paused"
    resumed = run_json(db_path, capsys, "retention", "resume", "portal_access_log")
    assert resumed["status"] == "active"


def test_retention_cli_refusals(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # The audit log is not an allowlisted target.
    with pytest.raises(SystemExit) as excinfo:
        run_captured(db_path, capsys, "retention", "set", "audit_log", "--days", "90")
    assert excinfo.value.code != 0
    assert "invalid choice" in capsys.readouterr().err
    # Sweeping an unconfigured target is a typed refusal, not a no-op.
    code, _out, err = run_captured(db_path, capsys, "retention", "sweep", "readings", "--at", NOW)
    assert code != 0
    assert "no retention policy" in err
    # What-if preview sizes an archive without configuring anything.
    preview = run_json(
        db_path,
        capsys,
        "retention",
        "preview",
        "readings",
        "--days",
        "730",
        "--at",
        NOW,
    )
    assert preview["targets"][0]["action"] == "archive_only"
