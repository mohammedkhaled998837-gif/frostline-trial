"""CLI tests for the ``defrost`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import chambers
from frostline import db as db_module
from frostline.defrost_schema import apply_defrost_schema

MONDAY = "2026-12-28"


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_defrost_schema(conn)
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer one",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    conn.close()
    return str(path)


def test_defrost_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "defrost",
        "create",
        "FZ-01",
        "monday",
        "02:30",
        "45",
        "--note",
        "Coil A",
    )
    assert created["chamber_code"] == "FZ-01"
    assert created["day"] == "monday"
    assert created["ends_at"] == "03:15"
    parked = run_json(
        db_path, capsys, "defrost", "create", "FZ-01", "thursday", "02:30", "45", "--disabled"
    )
    assert parked["enabled"] is False

    listed = run_json(db_path, capsys, "defrost", "list", "--chamber", "FZ-01")
    assert [entry["id"] for entry in listed] == [created["id"], parked["id"]]
    shown = run_json(db_path, capsys, "defrost", "show", str(created["id"]))
    assert shown["note"] == "Coil A"

    nxt = run_json(db_path, capsys, "defrost", "next", "FZ-01", "--after", f"{MONDAY}T00:00:00Z")
    assert nxt["next_run"]["run_starts_at"] == f"{MONDAY}T02:30:00Z"
    upcoming = run_json(db_path, capsys, "defrost", "next", "--after", f"{MONDAY}T00:00:00Z")
    assert [run["id"] for run in upcoming] == [created["id"]]

    # check exits 1 while the chamber is defrosting.
    code, out, _err = run_captured(
        db_path, capsys, "defrost", "check", "FZ-01", "--at", f"{MONDAY}T02:45:00Z", "--json"
    )
    assert code == 1
    assert '"defrosting": true' in out
    code, _out, _err = run_captured(
        db_path, capsys, "defrost", "check", "FZ-01", "--at", f"{MONDAY}T03:15:00Z"
    )
    assert code == 0

    updated = run_json(db_path, capsys, "defrost", "update", str(parked["id"]), "--enabled")
    assert updated["changed"] == ["enabled"]
    deleted = run_json(db_path, capsys, "defrost", "delete", str(created["id"]))
    assert deleted["deleted"] is True
    code, _out, _err = run_captured(db_path, capsys, "defrost", "show", str(created["id"]))
    assert code == 3


def test_defrost_cli_refusals(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(
        db_path, capsys, "defrost", "create", "FZ-99", "monday", "02:30", "45"
    )
    assert code == 3
    assert "chamber not found" in err
    code, _out, _err = run_captured(
        db_path, capsys, "defrost", "create", "FZ-01", "funday", "02:30", "45"
    )
    assert code == 2
    run_json(db_path, capsys, "defrost", "create", "FZ-01", "monday", "02:30", "45")
    code, _out, err = run_captured(
        db_path, capsys, "defrost", "create", "FZ-01", "monday", "03:00", "30"
    )
    assert code == 4
    assert "overlaps schedule" in err
    with pytest.raises(SystemExit) as excinfo:
        run_captured(db_path, capsys, "defrost", "update", "1", "--enabled", "--disabled")
    assert excinfo.value.code == 2
