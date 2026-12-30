"""CLI tests for the ``asset-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import assets
from frostline import db as db_module
from frostline.assethold_schema import apply_assethold_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_assethold_schema(conn)
    assets.register_asset(
        conn,
        code="FORK-1",
        name="Reach forklift",
        category="handling",
        acquired_on="2024-01-15",
        cost_cents=900000,
        salvage_cents=90000,
        useful_life_months=60,
    )
    conn.close()
    return str(path)


def test_asset_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "asset-holds", "check", "FORK-1")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "asset-holds",
        "place",
        "FORK-1",
        "Mast chain cracked",
        "--category",
        "damage",
        "--severity",
        "critical",
        "--review-by",
        "2027-01-15",
    )
    assert created["asset_code"] == "FORK-1"
    assert created["category"] == "damage"
    assert created["severity"] == "critical"
    assert created["status"] == "active"

    # A second active hold for the same asset is refused.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "asset-holds",
        "place",
        "FORK-1",
        "Hydraulic leak",
        "--category",
        "damage",
        "--severity",
        "major",
    )
    assert code == 4
    assert "already has active service hold" in err

    listed = run_json(db_path, capsys, "asset-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "asset-holds", "show", str(created["id"]))
    assert shown["reason"] == "Mast chain cracked"

    updated = run_json(
        db_path,
        capsys,
        "asset-holds",
        "update",
        str(created["id"]),
        "--review-by",
        "2027-01-20",
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "asset-holds", "check", "FORK-1")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "asset-holds",
        "release",
        str(created["id"]),
        "--note",
        "Chain replaced and load-tested",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Chain replaced and load-tested"

    code, _out, _err = run_captured(db_path, capsys, "asset-holds", "check", "FORK-1")
    assert code == 0


def test_asset_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown asset, bad date, and a missing hold are typed refusals.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "asset-holds",
        "place",
        "VAN-9",
        "Brake fault",
        "--category",
        "damage",
        "--severity",
        "major",
    )
    assert code == 3
    assert "asset" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "asset-holds",
        "place",
        "FORK-1",
        "Mast damage",
        "--category",
        "damage",
        "--severity",
        "major",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "asset-holds", "show", "999")
    assert code == 3
    assert "asset hold" in err
