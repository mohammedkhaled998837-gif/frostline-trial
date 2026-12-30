"""CLI tests for the purchasing command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_captured, run_json
from frostline import db as db_module
from frostline.purchasing_schema import apply_purchasing_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_purchasing_schema(conn)
    conn.close()
    return str(path)


def test_purchasing_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    supplier = run_json(
        db_path, capsys, "purchasing", "supplier", "add", "FILM-CO", "Film Co", "--terms", "45"
    )
    assert supplier["payment_terms_days"] == 45  # type: ignore[index]
    order = run_json(
        db_path,
        capsys,
        "purchasing",
        "po",
        "create",
        "FILM-CO",
        "--line",
        "STRETCH-FILM:100:250",
        "--line",
        "GLOVES-L:50:900",
        "--expected",
        "2026-12-30",
    )
    number = order["number"]  # type: ignore[index]
    assert order["total_cents"] == 70_000  # type: ignore[index]
    run_json(db_path, capsys, "purchasing", "po", "approve", number)
    received = run_json(
        db_path,
        capsys,
        "purchasing",
        "po",
        "receive",
        number,
        "--line",
        "1:100",
        "--line",
        "2:48:2",
        "--at",
        "2026-12-20T08:00:00Z",
        "--reference",
        "DN-1",
    )
    assert received["status"] == "partially_received"  # type: ignore[index]
    invoice = run_json(
        db_path,
        capsys,
        "purchasing",
        "invoice",
        "record",
        "FILM-CO",
        "INV-88",
        number,
        "--issued",
        "2026-12-28",
        "--line",
        "1:100:260",
        "--line",
        "0:1:1500",
    )
    assert invoice["total_cents"] == 27_500  # type: ignore[index]
    match = run_json(db_path, capsys, "purchasing", "report", "match", "--variances-only")
    assert match["variance_count"] == 2  # type: ignore[index]
    paid = run_json(db_path, capsys, "purchasing", "invoice", "pay", "FILM-CO", "INV-88", "27500")
    assert paid["status"] == "paid"  # type: ignore[index]
    aging = run_json(db_path, capsys, "purchasing", "report", "aging")
    assert aging["total_cents"] == 0  # type: ignore[index]
    assert run(db_path, "purchasing", "po", "list") == 0
    capsys.readouterr()


def test_purchasing_cli_errors_are_typed(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(db_path, capsys, "purchasing", "supplier", "show", "NOPE")
    assert code == 3
    assert "not found" in err
    run_json(db_path, capsys, "purchasing", "supplier", "add", "FILM-CO", "Film Co")
    code, _out, err = run_captured(
        db_path, capsys, "purchasing", "po", "create", "FILM-CO", "--line", "BAD-SPEC"
    )
    assert code == 2
    assert "ITEM:QTY:UNIT_CENTS" in err
