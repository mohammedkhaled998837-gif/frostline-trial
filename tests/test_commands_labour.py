"""CLI tests for the labour command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.labour_schema import apply_labour_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_labour_schema(conn)
    conn.close()
    return str(path)


def test_labour_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    worker = run_json(
        db_path,
        capsys,
        "labour",
        "worker",
        "add",
        "W-01",
        "Sam Picker",
        "--role",
        "picker",
        "--rate",
        "18.50",
    )
    assert worker["code"] == "W-01"  # type: ignore[index]
    assert worker["hourly_rate_cents"] == 1850  # type: ignore[index]

    shift = run_json(
        db_path,
        capsys,
        "labour",
        "shift",
        "add",
        "W-01",
        "2026-12-26T06:00:00Z",
        "2026-12-26T16:00:00Z",
        "--break-minutes",
        "30",
        "--standard-minutes",
        "480",
        "--overtime-bps",
        "15000",
    )
    assert shift["standard_minutes"] == 480  # type: ignore[index]
    assert shift["overtime_multiplier_bps"] == 15000  # type: ignore[index]
    assert shift["pay_cents"] == 18963  # type: ignore[index]
    assert shift["overtime_minutes"] == 90  # type: ignore[index]

    task = run_json(
        db_path,
        capsys,
        "labour",
        "task",
        "add",
        "pick",
        "Pick order ORD-1001",
        "--planned-minutes",
        "45",
        "--reference-kind",
        "order",
        "--reference-code",
        "ORD-1001",
        "--priority",
        "high",
        "--window-start",
        "2026-12-26T07:00:00Z",
        "--window-end",
        "2026-12-26T08:00:00Z",
    )
    task_id = str(task["id"])  # type: ignore[index]
    assigned = run_json(
        db_path,
        capsys,
        "labour",
        "task",
        "assign",
        task_id,
        "W-01",
        "--shift",
        str(shift["id"]),  # type: ignore[index]
    )
    assert assigned["status"] == "assigned"  # type: ignore[index]
    run_json(
        db_path,
        capsys,
        "labour",
        "task",
        "start",
        task_id,
        "--at",
        "2026-12-26T07:05:00Z",
    )
    done = run_json(
        db_path,
        capsys,
        "labour",
        "task",
        "complete",
        task_id,
        "--at",
        "2026-12-26T07:57:00Z",
    )
    assert done["actual_minutes"] == 52  # type: ignore[index]

    cost = run_json(
        db_path,
        capsys,
        "labour",
        "report",
        "cost",
        "--since",
        "2026-12-26",
        "--until",
        "2026-12-26",
    )
    assert cost["pay_cents"] == 18963  # type: ignore[index]
    throughput = run_json(
        db_path,
        capsys,
        "labour",
        "report",
        "throughput",
        "--since",
        "2026-12-26",
        "--until",
        "2026-12-26",
    )
    assert throughput["tasks"] == 1  # type: ignore[index]
    aging = run_json(db_path, capsys, "labour", "report", "aging")
    assert aging["open_tasks"] == 0  # type: ignore[index]


def test_labour_cli_errors_and_lists(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(db_path, capsys, "labour", "worker", "add", "W-01", "Sam", "--rate", "10")
    assert run(db_path, "labour", "worker", "add", "W-01", "Dupe") == 4
    assert run(db_path, "labour", "worker", "show", "W-99") == 3
    capsys.readouterr()
    workers = run_json(db_path, capsys, "labour", "worker", "list")
    assert [w["code"] for w in workers] == ["W-01"]  # type: ignore[union-attr]
    assert run(db_path, "labour", "worker", "status", "W-01", "suspended") == 0
    capsys.readouterr()
    assert (
        run(
            db_path,
            "labour",
            "shift",
            "add",
            "W-01",
            "2026-12-26T06:00:00Z",
            "2026-12-26T14:00:00Z",
            "--standard-minutes",
            "480",
            "--overtime-bps",
            "15000",
        )
        == 5
    )
    capsys.readouterr()
    tasks = run_json(db_path, capsys, "labour", "task", "list", "--status", "open")
    assert tasks == []


def test_shift_add_requires_site_labour_policy(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # Neither policy flag may be omitted: there is no silent
    # standard day or overtime premium to fall back on.
    run_json(db_path, capsys, "labour", "worker", "add", "W-01", "Sam", "--rate", "10")
    base = [
        "labour",
        "shift",
        "add",
        "W-01",
        "2026-12-26T06:00:00Z",
        "2026-12-26T14:00:00Z",
    ]
    flags = ["--standard-minutes", "480", "--overtime-bps", "15000"]
    for omitted in range(0, len(flags), 2):
        argv = [*base, *flags[:omitted], *flags[omitted + 2 :]]
        with pytest.raises(SystemExit) as excinfo:
            run(db_path, *argv)
        assert excinfo.value.code == 2, argv
        assert "required" in capsys.readouterr().err
    with pytest.raises(SystemExit) as excinfo:
        run(db_path, *base, "--help")
    assert excinfo.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "site labour policy (no default)" in help_text
    assert help_text.count("no default") == 2
