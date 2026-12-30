"""CLI tests for the ``site-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import sites
from frostline.sitehold_schema import apply_sitehold_schema
from frostline.sites_schema import apply_migration_3


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_migration_3(conn)
    apply_sitehold_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    conn.close()
    return str(path)


def test_site_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "site-holds", "check", "NORTH")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "site-holds",
        "place",
        "NORTH",
        "Roof leak over chamber row",
        "--category",
        "maintenance",
        "--severity",
        "critical",
        "--review-by",
        "2027-01-15",
    )
    assert created["site_code"] == "NORTH"
    assert created["category"] == "maintenance"
    assert created["severity"] == "critical"
    assert created["status"] == "active"

    # A second active hold for the same site is refused.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "site-holds",
        "place",
        "NORTH",
        "Dock leveller failed",
        "--category",
        "maintenance",
        "--severity",
        "major",
    )
    assert code == 4
    assert "already has active operations hold" in err

    listed = run_json(db_path, capsys, "site-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "site-holds", "show", str(created["id"]))
    assert shown["reason"] == "Roof leak over chamber row"

    updated = run_json(
        db_path,
        capsys,
        "site-holds",
        "update",
        str(created["id"]),
        "--review-by",
        "2027-01-20",
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "site-holds", "check", "NORTH")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "site-holds",
        "release",
        str(created["id"]),
        "--note",
        "Roof repaired and inspected",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Roof repaired and inspected"

    code, _out, _err = run_captured(db_path, capsys, "site-holds", "check", "NORTH")
    assert code == 0


def test_site_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown site, bad date, and a missing hold are typed refusals.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "site-holds",
        "place",
        "EAST",
        "Roof leak",
        "--category",
        "maintenance",
        "--severity",
        "major",
    )
    assert code == 3
    assert "site" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "site-holds",
        "place",
        "NORTH",
        "Roof leak",
        "--category",
        "maintenance",
        "--severity",
        "major",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "site-holds", "show", "999")
    assert code == 3
    assert "site hold" in err
