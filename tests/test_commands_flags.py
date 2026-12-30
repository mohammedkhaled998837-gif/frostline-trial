"""CLI tests for the ``flags`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.flags_schema import apply_flags_schema
from frostline.timeutil import now_ts


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_flags_schema(conn)
    conn.execute(
        "INSERT INTO customers (code, name, created_at) VALUES ('ACME', 'Acme Foods', ?)",
        (now_ts(),),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_flag_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path, capsys, "flags", "create", "new-picking-flow", "--description", "Wave picking v2"
    )
    assert created["enabled"] is False
    assert created["rollout_percent"] == 0

    # Off is a failing exit for scripts, with the reason in JSON.
    code, out, _err = run_captured(
        db_path, capsys, "flags", "evaluate", "new-picking-flow", "--json"
    )
    assert code == 1
    assert '"flag_disabled"' in out

    updated = run_json(
        db_path, capsys, "flags", "update", "new-picking-flow", "--enable", "--rollout", "100"
    )
    assert updated["changed"] == ["enabled", "rollout_percent"]
    judged = run_json(db_path, capsys, "flags", "evaluate", "new-picking-flow")
    assert judged["enabled"] is True and judged["reason"] == "enabled"

    # A customer override holds ACME back even at 100% rollout.
    override = run_json(
        db_path, capsys, "flags", "override", "new-picking-flow", "customer", "ACME", "--off"
    )
    assert override["enabled"] is False
    code, out, _err = run_captured(
        db_path, capsys, "flags", "evaluate", "new-picking-flow", "--customer", "ACME", "--json"
    )
    assert code == 1
    assert '"customer_override_off"' in out

    shown = run_json(db_path, capsys, "flags", "show", "new-picking-flow")
    assert shown["overrides"][0]["subject_code"] == "ACME"
    listed = run_json(db_path, capsys, "flags", "list", "--enabled")
    assert [entry["key"] for entry in listed] == ["new-picking-flow"]
    history = run_json(db_path, capsys, "flags", "history", "new-picking-flow")
    assert [entry["action"] for entry in history] == ["override_set", "updated", "created"]

    removed = run_json(
        db_path, capsys, "flags", "override-remove", "new-picking-flow", "customer", "ACME"
    )
    assert removed["removed"] is True
    judged = run_json(
        db_path, capsys, "flags", "evaluate", "new-picking-flow", "--customer", "ACME"
    )
    assert judged["enabled"] is True


def test_unknown_flag_and_human_output(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _err = run_captured(db_path, capsys, "flags", "evaluate", "missing", "--json")
    assert code == 1
    assert '"unknown_flag"' in out
    run_json(db_path, capsys, "flags", "create", "quiet-flag")
    code, out, _err = run_captured(db_path, capsys, "flags", "list")
    assert code == 0
    assert "quiet-flag" in out
    # A duplicate key is a typed conflict, not a crash.
    code, _out, err = run_captured(db_path, capsys, "flags", "create", "QUIET-FLAG")
    assert code != 0
    assert "already exists" in err
