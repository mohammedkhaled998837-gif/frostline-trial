"""The README quick start, executed.

Documentation that shows commands nobody runs rots quietly: a renamed
flag or a changed workflow breaks the first experience a new operator
has, and nobody notices until they do. This test extracts the
``frostline ...`` lines from the README quick-start block and runs
them, in order, against a temporary database through ``cli.main``,
asserting every exit code and the outputs that matter. The only
change from the printed commands is the database location, redirected
to the test's temporary directory; the ``export`` lines are shell
setup and are skipped.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from frostline import cli

README = Path(__file__).resolve().parent.parent / "README.md"


def quick_start_commands() -> list[list[str]]:
    """The frostline commands from the README quick-start bash block."""
    text = README.read_text(encoding="utf-8")
    section = text.split("## Quick start", 1)[1]
    block = section.split("```bash", 1)[1].split("```", 1)[0]
    commands: list[list[str]] = []
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith("frostline "):
            commands.append(shlex.split(stripped)[1:])
    return commands


def test_readme_quick_start_runs_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commands = quick_start_commands()
    # Guard the extraction itself: if the README is restructured and
    # this finds nothing, the test must fail, not pass vacuously.
    assert len(commands) >= 20, f"only found {len(commands)} quick-start commands"
    assert commands[0][:2] == ["chamber", "add"]
    assert commands[-1] == ["doctor"]

    db_path = str(tmp_path / "warehouse.db")
    outputs: list[str] = []
    for argv in commands:
        exit_code = cli.main(["--db", db_path, *argv])
        captured = capsys.readouterr()
        assert exit_code == 0, f"{argv} exited {exit_code}: {captured.err}"
        outputs.append(captured.out)

    joined = "\n".join(outputs)
    # The receipt completed, the order shipped, 60 of 100 cases remain,
    # the ledger reconciles, and the doctor is happy.
    assert "completed" in joined
    assert "shipped" in joined
    assert "60" in joined
    assert "CH-8841" in joined or "ColdHaul" in joined


def test_readme_quick_start_state_is_queryable_as_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = str(tmp_path / "warehouse.db")
    for argv in quick_start_commands():
        assert cli.main(["--db", db_path, *argv]) == 0
        capsys.readouterr()

    assert cli.main(["--db", db_path, "stock", "list", "--customer", "ACME", "--json"]) == 0
    stock = json.loads(capsys.readouterr().out)
    assert len(stock) == 1
    assert stock[0]["qty_units"] == 60
    assert stock[0]["reserved_units"] == 0

    assert cli.main(["--db", db_path, "order", "show", "ORD-2001", "--json"]) == 0
    order = json.loads(capsys.readouterr().out)
    assert order["status"] == "shipped"
    assert order["tracking"] == "CH-8841"

    assert cli.main(["--db", db_path, "excursion", "list", "--status", "open", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []
