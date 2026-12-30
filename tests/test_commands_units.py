"""CLI tests for the ``units`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.units_schema import apply_units_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_units_schema(conn)
    conn.close()
    return str(path)


def test_unit_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seeded = run_json(db_path, capsys, "units", "seed")
    assert "lb" in seeded["created"]
    assert run_json(db_path, capsys, "units", "seed")["created"] == []

    created = run_json(
        db_path,
        capsys,
        "units",
        "create",
        "case24",
        "case of 24",
        "count",
        "--factor",
        "24",
        "--description",
        "supplier case",
    )
    assert created["factor"] == "24"
    assert created["dimension"] == "count"

    converted = run_json(db_path, capsys, "units", "convert", "2.5", "lb", "kg")
    assert converted["result"] == "1.133981"
    assert converted["result_exact"] == "45359237/40000000"
    cases = run_json(db_path, capsys, "units", "convert", "3", "case24", "ea", "--places", "0")
    assert cases["result"] == "72"

    listed = run_json(db_path, capsys, "units", "list", "--dimension", "mass")
    assert [entry["code"] for entry in listed] == ["mg", "g", "oz", "lb", "kg", "t"]
    shown = run_json(db_path, capsys, "units", "show", "LB")
    assert shown["factor_decimal"] == "0.45359237"

    updated = run_json(
        db_path, capsys, "units", "update", "case24", "--name", "case of twenty-four"
    )
    assert updated["changed"] == ["name"]

    retired = run_json(
        db_path, capsys, "units", "retire", "case24", "--reason", "pack size changed"
    )
    assert retired["status"] == "retired"
    code, _, err = run_captured(db_path, capsys, "units", "convert", "1", "case24", "ea")
    assert code == 5
    assert "retired" in err

    back = run_json(db_path, capsys, "units", "reactivate", "case24")
    assert back["status"] == "active"


def test_unit_cli_refusals(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(db_path, capsys, "units", "seed")

    code, _, err = run_captured(
        db_path,
        capsys,
        "units",
        "create",
        "bad",
        "bad unit",
        "mass",
        "--factor",
        "2",
        "--factor-num",
        "2",
    )
    assert code == 2
    assert "not both" in err

    code, _, err = run_captured(
        db_path, capsys, "units", "create", "bad", "bad unit", "mass", "--factor", "1/0"
    )
    assert code == 2
    assert "factor" in err

    code, _, err = run_captured(db_path, capsys, "units", "create", "KG", "kilogram", "mass")
    assert code == 4
    assert "already exists" in err

    code, _, err = run_captured(db_path, capsys, "units", "convert", "1", "kg", "L")
    assert code == 2
    assert "cannot convert" in err

    code, _, err = run_captured(db_path, capsys, "units", "show", "stone")
    assert code == 3
    assert "not found" in err
