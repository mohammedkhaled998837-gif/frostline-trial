"""The tutorial, executed.

``docs/tutorial.md`` promises that every ``frostline`` command it
shows runs verbatim, in order, against a fresh database. This test
keeps that promise: it extracts the command lines from the
tutorial's bash blocks and runs them through ``cli.main`` against a
temporary database, asserting every exit code and the end state the
prose describes (FEFO shipment, count variance applied, excursion
resolved, credit applied). The only substitution is the database
path; the ``export`` lines are shell setup and are skipped.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from frostline import cli

TUTORIAL = Path(__file__).resolve().parent.parent / "docs" / "tutorial.md"


def tutorial_commands() -> list[list[str]]:
    """Every frostline command in the tutorial's bash blocks, in order."""
    commands: list[list[str]] = []
    in_bash_block = False
    for line in TUTORIAL.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_bash_block = stripped == "```bash" and not in_bash_block
            continue
        if in_bash_block and stripped.startswith("frostline "):
            commands.append(shlex.split(stripped)[1:])
    return commands


def run_tutorial(db_path: str, capsys: pytest.CaptureFixture[str]) -> list[str]:
    outputs: list[str] = []
    for argv in tutorial_commands():
        exit_code = cli.main(["--db", db_path, *argv])
        captured = capsys.readouterr()
        assert exit_code == 0, f"{argv} exited {exit_code}: {captured.err}"
        outputs.append(captured.out)
    return outputs


def test_tutorial_runs_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    commands = tutorial_commands()
    # Guard the extraction itself: a restructured tutorial must fail
    # here, not pass vacuously.
    assert len(commands) >= 40, f"only found {len(commands)} tutorial commands"
    assert commands[0][:2] == ["chamber", "add"]
    assert commands[-1] == ["doctor"]

    outputs = run_tutorial(str(tmp_path / "warehouse.db"), capsys)
    joined = "\n".join(outputs)
    # The receipt completed with damage quarantined, the order
    # shipped, the excursion was resolved, and the credit landed.
    assert "completed" in joined
    assert "shipped" in joined
    assert "CH-5520" in joined
    assert "resolved" in joined
    assert "CN-2026-0001" in joined


def test_tutorial_end_state_is_queryable_as_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = str(tmp_path / "warehouse.db")
    run_tutorial(db_path, capsys)

    # FEFO drew the March lot dry and 20 cases from the June lot;
    # the count then removed 2 more. 94 good cases remain, plus the
    # 4 damaged cases sitting in quarantine.
    assert cli.main(["--db", db_path, "stock", "list", "--customer", "HARBOUR", "--json"]) == 0
    stock = json.loads(capsys.readouterr().out)
    by_lot = {row["lot_code"]: row for row in stock if row["qty_units"] > 0}
    assert by_lot["LOT-2606"]["qty_units"] == 94
    assert by_lot["LOT-2606"]["reserved_units"] == 0
    assert "LOT-2603" not in by_lot
    damaged = [row for row in stock if row["lot_code"].endswith("-DMG")]
    assert sum(row["qty_units"] for row in damaged) == 4

    assert cli.main(["--db", db_path, "order", "show", "ORD-4001", "--json"]) == 0
    order = json.loads(capsys.readouterr().out)
    assert order["status"] == "shipped"
    assert order["tracking"] == "CH-5520"

    assert cli.main(["--db", db_path, "excursion", "list", "--status", "open", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []

    # The credit note was fully applied, so no unapplied credit is
    # left and the invoice balance dropped by exactly the credit.
    assert cli.main(["--db", db_path, "credit", "show", "CN-2026-0001", "--json"]) == 0
    note = json.loads(capsys.readouterr().out)
    assert note["status"] == "applied"
    assert note["amount_cents"] == 2000

    assert cli.main(["--db", db_path, "movement", "verify", "--json"]) == 0
    verify = json.loads(capsys.readouterr().out)
    assert verify["ok"] is True
