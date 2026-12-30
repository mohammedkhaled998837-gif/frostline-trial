"""CLI tests for the ``site-hours`` group."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import sites
from frostline.sitehours_schema import apply_sitehours_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_sitehours_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store", timezone="Africa/Cairo")
    conn.close()
    return str(path)


def test_site_hours_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(db_path, capsys, "site-hours", "set-timezone", "NORTH")
    assert created["timezone"] == "Africa/Cairo"
    assert created["changed"] == ["timezone"]

    monday = run_json(db_path, capsys, "site-hours", "set-day", "NORTH", "monday", "08:00", "17:00")
    assert monday["day"] == "monday"
    assert monday["overnight"] is False
    friday = run_json(db_path, capsys, "site-hours", "set-day", "NORTH", "fri", "22:00", "06:00")
    assert friday["overnight"] is True

    shown = run_json(db_path, capsys, "site-hours", "show", "NORTH")
    assert shown["open_days"] == 2
    assert [day["closed"] for day in shown["days"]] == [
        False,
        True,
        True,
        True,
        False,
        True,
        True,
    ]

    listed = run_json(db_path, capsys, "site-hours", "list")
    assert [(entry["site_code"], entry["open_days"]) for entry in listed] == [("NORTH", 2)]

    # Monday 2026-12-28 10:00 Cairo time is 08:00Z: open, exit 0.
    code, out, _err = run_captured(
        db_path, capsys, "site-hours", "check", "NORTH", "--at", "2026-12-28T08:00:00Z", "--json"
    )
    assert code == 0
    assert json.loads(out)["open"] is True

    # Saturday 2027-01-02 12:00 Cairo time: the Friday night shift is
    # long over and Saturday has no window, so closed with exit 1.
    code, out, _err = run_captured(
        db_path, capsys, "site-hours", "check", "NORTH", "--at", "2027-01-02T10:00:00Z", "--json"
    )
    assert code == 1
    result = json.loads(out)
    assert result["open"] is False
    assert result["next_change_utc"] == "2027-01-04T06:00:00Z"

    closed = run_json(db_path, capsys, "site-hours", "close-day", "NORTH", "friday")
    assert closed["closed"] is True
    deleted = run_json(db_path, capsys, "site-hours", "delete", "NORTH")
    assert deleted["deleted"] is True
    assert deleted["open_days"] == 1


def test_site_hours_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(
        db_path, capsys, "site-hours", "set-day", "NORTH", "monday", "08:00", "17:00"
    )
    assert code == 3  # no profile yet: the time zone is never a silent default
    assert "site hours profile" in err

    code, _out, err = run_captured(db_path, capsys, "site-hours", "set-timezone", "NORTH", "Cairo")
    assert code == 2
    assert "timezone" in err

    code, _out, err = run_captured(db_path, capsys, "site-hours", "show", "EAST")
    assert code == 3
    assert "site" in err

    run_json(db_path, capsys, "site-hours", "set-timezone", "NORTH", "UTC")
    code, _out, err = run_captured(
        db_path, capsys, "site-hours", "set-day", "NORTH", "funday", "08:00", "17:00"
    )
    assert code == 2
    assert "weekday" in err

    code, _out, err = run_captured(
        db_path, capsys, "site-hours", "set-day", "NORTH", "monday", "08:00", "08:00"
    )
    assert code == 2
    assert "empty" in err
