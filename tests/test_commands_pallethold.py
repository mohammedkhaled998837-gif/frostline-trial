"""CLI tests for the ``pallet-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import pallets
from frostline.pallethold_schema import apply_pallethold_schema
from frostline.pallets_schema import apply_pallets_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_pallets_schema(conn)
    apply_pallethold_schema(conn)
    pallets.create_pallet_type(
        conn,
        code="EUR-1",
        name="EUR exchange pallet",
        deposit_cents=1250,
    )
    conn.close()
    return str(path)


def test_pallet_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "pallet-holds", "check", "EUR-1")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "pallet-holds",
        "place",
        "EUR-1",
        "Deck boards cracked",
        "--category",
        "damage",
        "--severity",
        "critical",
        "--review-by",
        "2027-01-15",
    )
    assert created["pallet_code"] == "EUR-1"
    assert created["category"] == "damage"
    assert created["severity"] == "critical"
    assert created["status"] == "active"

    # A second active hold for the same pallet type is refused.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "pallet-holds",
        "place",
        "EUR-1",
        "Nails proud of deck",
        "--category",
        "safety",
        "--severity",
        "major",
    )
    assert code == 4
    assert "already has active pool hold" in err

    listed = run_json(db_path, capsys, "pallet-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "pallet-holds", "show", str(created["id"]))
    assert shown["reason"] == "Deck boards cracked"

    updated = run_json(
        db_path,
        capsys,
        "pallet-holds",
        "update",
        str(created["id"]),
        "--review-by",
        "2027-01-20",
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "pallet-holds", "check", "EUR-1")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "pallet-holds",
        "release",
        str(created["id"]),
        "--note",
        "Pool inspected and sorted",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Pool inspected and sorted"

    code, _out, _err = run_captured(db_path, capsys, "pallet-holds", "check", "EUR-1")
    assert code == 0


def test_pallet_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown pallet type, bad date, and a missing hold are typed refusals.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "pallet-holds",
        "place",
        "WOOD-9",
        "Deck damage",
        "--category",
        "damage",
        "--severity",
        "major",
    )
    assert code == 3
    assert "pallet type" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "pallet-holds",
        "place",
        "EUR-1",
        "Deck damage",
        "--category",
        "damage",
        "--severity",
        "major",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "pallet-holds", "show", "999")
    assert code == 3
    assert "pallet hold" in err
