"""CLI tests for the ``holidays`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import sites
from frostline.holidays_schema import apply_holidays_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_holidays_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    conn.close()
    return str(path)


def test_holiday_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "holidays",
        "create",
        "2026-12-25",
        "Christmas Day",
        "--recurring",
    )
    assert created["recurring"] is True
    assert created["site_code"] is None

    run_json(
        db_path,
        capsys,
        "holidays",
        "create",
        "2026-12-24",
        "North shutdown",
        "--site",
        "NORTH",
    )
    listed = run_json(db_path, capsys, "holidays", "list", "--year", "2027", "--site", "NORTH")
    assert [(entry["date"], entry["name"]) for entry in listed] == [("2027-12-25", "Christmas Day")]

    shown = run_json(db_path, capsys, "holidays", "show", "2026-12-25", "Christmas Day")
    assert shown["stored_date"] == "2026-12-25"

    updated = run_json(
        db_path,
        capsys,
        "holidays",
        "update",
        "2026-12-24",
        "North shutdown",
        "--site",
        "NORTH",
        "--global",
    )
    assert updated["changed"] == ["site_code"]
    assert updated["site_code"] is None

    added = run_json(db_path, capsys, "holidays", "add", "2026-12-23", "1")
    assert added["result_date"] == "2026-12-28"
    counted = run_json(db_path, capsys, "holidays", "count", "2026-12-01", "2026-12-31")
    assert counted["business_days"] == 21
    next_day = run_json(db_path, capsys, "holidays", "next", "2026-12-23")
    assert next_day["next_business_day"] == "2026-12-28"

    deleted = run_json(db_path, capsys, "holidays", "delete", "2026-12-24", "North shutdown")
    assert deleted["deleted"] is True
    remaining = run_json(db_path, capsys, "holidays", "list")
    assert [entry["name"] for entry in remaining] == ["Christmas Day"]


def test_holiday_cli_check_exit_codes_and_refusals(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run_json(db_path, capsys, "holidays", "create", "2026-12-25", "Christmas Day")

    code, out, _ = run_captured(db_path, capsys, "holidays", "check", "2026-12-25", "--json")
    assert code == 1
    assert '"is_business_day": false' in out
    code, _, _ = run_captured(db_path, capsys, "holidays", "check", "2026-12-28", "--json")
    assert code == 0

    code, _, err = run_captured(
        db_path, capsys, "holidays", "create", "2026-12-25", "christmas day"
    )
    assert code == 4
    assert "already has" in err

    code, _, err = run_captured(
        db_path, capsys, "holidays", "create", "2026-12-26", "Regional day", "--site", "EAST"
    )
    assert code == 3
    assert "not found" in err

    code, _, err = run_captured(db_path, capsys, "holidays", "create", "2026-02-30", "Bad day")
    assert code == 2
    assert "holiday date" in err
