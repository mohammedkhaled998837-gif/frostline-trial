"""CLI tests for the ``door-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import dock
from frostline.doorhold_schema import apply_doorhold_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_doorhold_schema(conn)
    dock.create_door(conn, code="DOCK-1", kind="inbound")
    conn.close()
    return str(path)


def test_door_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "door-holds", "check", "DOCK-1")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "door-holds",
        "place",
        "DOCK-1",
        "Leveller plate cracked",
        "--category",
        "damage",
        "--severity",
        "critical",
        "--review-by",
        "2027-01-15",
    )
    assert created["door_code"] == "DOCK-1"
    assert created["category"] == "damage"
    assert created["severity"] == "critical"
    assert created["status"] == "active"

    # A second active hold for the same door is refused.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "door-holds",
        "place",
        "DOCK-1",
        "Seal torn",
        "--category",
        "damage",
        "--severity",
        "major",
    )
    assert code == 4
    assert "already has active access hold" in err

    listed = run_json(db_path, capsys, "door-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "door-holds", "show", str(created["id"]))
    assert shown["reason"] == "Leveller plate cracked"

    updated = run_json(
        db_path,
        capsys,
        "door-holds",
        "update",
        str(created["id"]),
        "--review-by",
        "2027-01-20",
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "door-holds", "check", "DOCK-1")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "door-holds",
        "release",
        str(created["id"]),
        "--note",
        "Leveller replaced and load-tested",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Leveller replaced and load-tested"

    code, _out, _err = run_captured(db_path, capsys, "door-holds", "check", "DOCK-1")
    assert code == 0


def test_door_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown door, bad date, and a missing hold are typed refusals.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "door-holds",
        "place",
        "DOCK-99",
        "Cracked",
        "--category",
        "damage",
        "--severity",
        "critical",
    )
    assert code == 3
    assert "dock door" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "door-holds",
        "place",
        "DOCK-1",
        "Cracked",
        "--category",
        "damage",
        "--severity",
        "critical",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "door-holds", "show", "999")
    assert code == 3
    assert "dock door access hold" in err
