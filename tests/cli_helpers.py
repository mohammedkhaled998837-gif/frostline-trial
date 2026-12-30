"""Shared CLI runner for command-group tests.

Every ``test_commands_*`` module drives the CLI the same way: point
``cli.main`` at a throwaway database file, and for JSON assertions
append ``--json``, require exit 0, and parse stdout. That pair of
helpers was copied into each module; it lives here now so a change
to the invocation shape is made once. Suites that assert on the
human output or the error text use :func:`run_captured`, the same
invocation with stdout and stderr returned alongside the exit code.

Import as ``from cli_helpers import run, run_json`` — pytest puts
the tests directory on the import path.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from frostline import cli


def run(db_path: str | Path, *argv: str) -> int:
    """Run one CLI invocation against ``db_path``; return the exit code."""
    return cli.main(["--db", str(db_path), *argv])


def run_captured(
    db_path: str | Path, capsys: pytest.CaptureFixture[str], *argv: str
) -> tuple[int, str, str]:
    """Run one CLI invocation; return exit code, stdout, and stderr."""
    code = run(db_path, *argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def run_json(db_path: str | Path, capsys: pytest.CaptureFixture[str], *argv: str) -> Any:
    """Run with ``--json``, require success, and parse stdout."""
    code, out, err = run_captured(db_path, capsys, *argv, "--json")
    assert code == 0, err
    return json.loads(out)
