"""CLI tests for the dock command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.dock_schema import apply_dock_schema

DAY = "2026-12-20"


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_dock_schema(conn)
    conn.close()
    return str(path)


def seed_registry(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    door = run_json(db_path, capsys, "dock", "door", "add", "DOCK-1", "--kind", "inbound")
    assert door["code"] == "DOCK-1"  # type: ignore[index]
    carrier = run_json(
        db_path,
        capsys,
        "dock",
        "carrier",
        "add",
        "FASTHAUL",
        "Fast Haul Ltd",
        "--contact-email",
        "ops@fasthaul.example",
    )
    assert carrier["contact_email"] == "ops@fasthaul.example"  # type: ignore[index]


def test_dock_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_registry(db_path, capsys)
    booked = run_json(
        db_path,
        capsys,
        "dock",
        "appointment",
        "book",
        "DOCK-1",
        "FASTHAUL",
        "receive",
        f"{DAY}T08:00:00Z",
        f"{DAY}T10:00:00Z",
        "--reference-kind",
        "receipt",
        "--reference-code",
        "RCV-1001",
        "--detention-rate",
        "0.85",
    )
    number = booked["number"]  # type: ignore[index]
    assert booked["detention_rate_cents_per_minute"] == 85  # type: ignore[index]

    # Overlapping booking is a clean conflict exit, not a traceback.
    assert (
        run(
            db_path,
            "dock",
            "appointment",
            "book",
            "DOCK-1",
            "FASTHAUL",
            "receive",
            f"{DAY}T09:00:00Z",
            f"{DAY}T11:00:00Z",
        )
        == 4
    )
    capsys.readouterr()

    checked = run_json(
        db_path,
        capsys,
        "dock",
        "appointment",
        "check-in",
        number,
        "--at",
        f"{DAY}T08:20:00Z",
    )
    assert checked["arrival_variance_minutes"] == 20  # type: ignore[index]
    run_json(db_path, capsys, "dock", "appointment", "loading", number, "--at", f"{DAY}T08:30:00Z")
    done = run_json(
        db_path,
        capsys,
        "dock",
        "appointment",
        "complete",
        number,
        "--at",
        f"{DAY}T10:40:00Z",
    )
    assert done["detention_minutes"] == 40  # type: ignore[index]
    assert done["detention_cents"] == 3400  # type: ignore[index]

    listing = run_json(db_path, capsys, "dock", "appointment", "list", "--date", DAY)
    assert len(listing) == 1  # type: ignore[arg-type]
    shown = run_json(db_path, capsys, "dock", "appointment", "show", number)
    assert shown["status"] == "completed"  # type: ignore[index]


def test_dock_reports_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_registry(db_path, capsys)
    booked = run_json(
        db_path,
        capsys,
        "dock",
        "appointment",
        "book",
        "DOCK-1",
        "FASTHAUL",
        "receive",
        f"{DAY}T08:00:00Z",
        f"{DAY}T10:00:00Z",
        "--detention-rate",
        "0.50",
    )
    number = booked["number"]  # type: ignore[index]
    run_json(db_path, capsys, "dock", "appointment", "check-in", number, "--at", f"{DAY}T08:10:00Z")
    run_json(db_path, capsys, "dock", "appointment", "complete", number, "--at", f"{DAY}T10:30:00Z")

    utilization = run_json(
        db_path,
        capsys,
        "dock",
        "report",
        "utilization",
        "--since",
        DAY,
        "--until",
        DAY,
    )
    doors = utilization["doors"]  # type: ignore[index]
    assert doors[0]["booked_minutes"] == 120
    punctuality = run_json(
        db_path,
        capsys,
        "dock",
        "report",
        "punctuality",
        "--since",
        DAY,
        "--until",
        DAY,
    )
    assert punctuality["carriers"][0]["on_time_basis_points"] == 10000  # type: ignore[index]
    detention = run_json(
        db_path,
        capsys,
        "dock",
        "report",
        "detention",
        "--since",
        DAY,
        "--until",
        DAY,
    )
    assert detention["total_detention_cents"] == 1500  # type: ignore[index]

    # Human output renders without JSON too.
    assert run(db_path, "dock", "door", "list") == 0
    assert "DOCK-1" in capsys.readouterr().out
    assert run(db_path, "dock", "carrier", "list") == 0
    assert "FASTHAUL" in capsys.readouterr().out
    assert run(db_path, "dock", "report", "detention", "--since", DAY, "--until", DAY) == 0
    assert "USD 15.00" in capsys.readouterr().out


def test_dock_status_and_no_show_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_registry(db_path, capsys)
    booked = run_json(
        db_path,
        capsys,
        "dock",
        "appointment",
        "book",
        "DOCK-1",
        "FASTHAUL",
        "receive",
        f"{DAY}T08:00:00Z",
        f"{DAY}T10:00:00Z",
    )
    number = booked["number"]  # type: ignore[index]
    # Too early for a no-show: state error exit code.
    assert run(db_path, "dock", "appointment", "no-show", number, "--at", f"{DAY}T10:10:00Z") == 5
    capsys.readouterr()
    marked = run_json(
        db_path,
        capsys,
        "dock",
        "appointment",
        "no-show",
        number,
        "--at",
        f"{DAY}T10:30:00Z",
    )
    assert marked["status"] == "no_show"  # type: ignore[index]

    door = run_json(db_path, capsys, "dock", "door", "status", "DOCK-1", "maintenance")
    assert door["status"] == "maintenance"  # type: ignore[index]
    carrier = run_json(db_path, capsys, "dock", "carrier", "status", "FASTHAUL", "suspended")
    assert carrier["status"] == "suspended"  # type: ignore[index]
    assert run(db_path, "dock", "door", "show", "DOCK-99") == 3
    capsys.readouterr()
