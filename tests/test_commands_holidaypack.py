"""CLI tests for the ``holiday-packs`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import sites
from frostline.holidaypack_schema import apply_holidaypack_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_holidaypack_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    conn.close()
    return str(path)


def test_pack_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "holiday-packs",
        "create",
        "EG-2027",
        "Egypt public holidays 2027",
        "--source",
        "Official gazette",
    )
    assert created["code"] == "EG-2027"
    assert created["entry_count"] == 0

    run_json(
        db_path,
        capsys,
        "holiday-packs",
        "add-entry",
        "EG-2027",
        "2027-01-07",
        "Coptic Christmas",
        "--recurring",
    )
    run_json(
        db_path,
        capsys,
        "holiday-packs",
        "add-entry",
        "EG-2027",
        "2027-04-25",
        "Sinai Liberation Day",
    )
    shown = run_json(db_path, capsys, "holiday-packs", "show", "EG-2027")
    assert shown["entry_count"] == 2
    entries = run_json(db_path, capsys, "holiday-packs", "entries", "EG-2027")
    assert [entry["date"] for entry in entries] == ["2027-01-07", "2027-04-25"]
    listed = run_json(db_path, capsys, "holiday-packs", "list")
    assert [pack["code"] for pack in listed] == ["EG-2027"]

    preview = run_json(db_path, capsys, "holiday-packs", "apply", "EG-2027", "--dry-run")
    assert preview["created_count"] == 2
    assert run_json(db_path, capsys, "holidays", "list") == []

    applied = run_json(db_path, capsys, "holiday-packs", "apply", "EG-2027")
    assert applied["created_count"] == 2
    calendar = run_json(db_path, capsys, "holidays", "list", "--year", "2028")
    assert [(entry["date"], entry["name"]) for entry in calendar] == [
        ("2028-01-07", "Coptic Christmas")
    ]
    again = run_json(db_path, capsys, "holiday-packs", "apply", "EG-2027", "--site", "NORTH")
    assert again["created_count"] == 2
    assert again["site_code"] == "NORTH"

    updated = run_json(
        db_path, capsys, "holiday-packs", "update", "EG-2027", "--description", "National days"
    )
    assert updated["changed"] == ["description"]
    removed = run_json(
        db_path,
        capsys,
        "holiday-packs",
        "remove-entry",
        "EG-2027",
        "2027-04-25",
        "Sinai Liberation Day",
    )
    assert removed["deleted"] is True
    deleted = run_json(db_path, capsys, "holiday-packs", "delete", "EG-2027")
    assert deleted["deleted"] is True
    assert run_json(db_path, capsys, "holiday-packs", "list") == []


def test_pack_cli_refusals(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(db_path, capsys, "holiday-packs", "create", "EG-2027", "Egypt 2027")

    code, _, err = run_captured(db_path, capsys, "holiday-packs", "create", "eg-2027", "Again")
    assert code == 4
    assert "already exists" in err

    code, _, err = run_captured(db_path, capsys, "holiday-packs", "show", "XX-2027")
    assert code == 3
    assert "not found" in err

    code, _, err = run_captured(
        db_path, capsys, "holiday-packs", "add-entry", "EG-2027", "2027-02-30", "Bad day"
    )
    assert code == 2
    assert "holiday date" in err

    code, _, err = run_captured(db_path, capsys, "holiday-packs", "apply", "EG-2027")
    assert code == 2
    assert "no entries" in err
