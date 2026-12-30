"""CLI tests for the ``container-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import yard
from frostline.containerhold_schema import apply_containerhold_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_containerhold_schema(conn)
    yard.create_vehicle(conn, plate="MSKU-204", kind="container")
    yard.create_vehicle(conn, plate="TRL-204")
    conn.close()
    return str(path)


def test_container_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "container-holds", "check", "MSKU-204")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "container-holds",
        "place",
        "MSKU-204",
        "Door seal torn",
        "--category",
        "damage",
        "--severity",
        "critical",
        "--review-by",
        "2027-01-15",
    )
    assert created["container_plate"] == "MSKU-204"
    assert created["category"] == "damage"
    assert created["severity"] == "critical"
    assert created["status"] == "active"

    # A second active hold for the same container is refused.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "container-holds",
        "place",
        "MSKU-204",
        "Floor boards stained",
        "--category",
        "damage",
        "--severity",
        "major",
    )
    assert code == 4
    assert "already has active cargo hold" in err

    listed = run_json(db_path, capsys, "container-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "container-holds", "show", str(created["id"]))
    assert shown["reason"] == "Door seal torn"

    updated = run_json(
        db_path,
        capsys,
        "container-holds",
        "update",
        str(created["id"]),
        "--review-by",
        "2027-01-20",
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "container-holds", "check", "MSKU-204")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "container-holds",
        "release",
        str(created["id"]),
        "--note",
        "Customs cleared the box",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Customs cleared the box"

    code, _out, _err = run_captured(db_path, capsys, "container-holds", "check", "MSKU-204")
    assert code == 0


def test_container_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown container, a trailer plate, a bad date, and a missing
    # hold are typed refusals.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "container-holds",
        "place",
        "WOOD-9",
        "Door damage",
        "--category",
        "damage",
        "--severity",
        "major",
    )
    assert code == 3
    assert "container" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "container-holds",
        "place",
        "TRL-204",
        "Door damage",
        "--category",
        "damage",
        "--severity",
        "major",
    )
    assert code == 5
    assert "not a container" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "container-holds",
        "place",
        "MSKU-204",
        "Door damage",
        "--category",
        "damage",
        "--severity",
        "major",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "container-holds", "show", "999")
    assert code == 3
    assert "container hold" in err
