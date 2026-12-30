"""CLI tests for the ``door-maintenance`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import dock, sites
from frostline.dock_schema import apply_dock_schema
from frostline.doormaint_schema import apply_doormaint_schema

DAY = "2026-12-28"


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_dock_schema(conn)
    apply_doormaint_schema(conn)
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="inbound", site_code="MAIN")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    dock.book_appointment(
        conn,
        door_code="DOCK-1",
        carrier_code="FASTHAUL",
        kind="receive",
        window_start=f"{DAY}T08:00:00Z",
        window_end=f"{DAY}T10:00:00Z",
    )
    conn.close()
    return str(path)


def test_maintenance_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Over the booked truck: refused until the operator allows it.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "door-maintenance",
        "create",
        "DOCK-1",
        f"{DAY}T06:00:00Z",
        f"{DAY}T18:00:00Z",
        "Leveller overhaul",
    )
    assert code == 4
    assert "still holds" in err

    created = run_json(
        db_path,
        capsys,
        "door-maintenance",
        "create",
        "DOCK-1",
        f"{DAY}T06:00:00Z",
        f"{DAY}T18:00:00Z",
        "Leveller overhaul",
        "--contractor",
        "Doorworks Ltd",
        "--work-order",
        "WO-1042",
        "--allow-booked",
    )
    assert created["door_code"] == "DOCK-1"
    assert created["status"] == "scheduled"
    assert created["contractor"] == "Doorworks Ltd"
    assert len(created["appointment_conflicts"]) == 1

    listed = run_json(db_path, capsys, "door-maintenance", "list", "--door", "DOCK-1")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "door-maintenance", "show", str(created["id"]))
    assert shown["work"] == "Leveller overhaul"

    # check exits 1 while the door is under maintenance.
    code, out, _err = run_captured(
        db_path,
        capsys,
        "door-maintenance",
        "check",
        "DOCK-1",
        "--at",
        f"{DAY}T09:00:00Z",
        "--json",
    )
    assert code == 1
    assert '"under_maintenance": true' in out
    code, _out, _err = run_captured(
        db_path, capsys, "door-maintenance", "check", "DOCK-1", "--at", f"{DAY}T18:00:00Z"
    )
    assert code == 0

    updated = run_json(
        db_path,
        capsys,
        "door-maintenance",
        "update",
        str(created["id"]),
        "--work",
        "Leveller and seal",
    )
    assert updated["changed"] == ["work"]
    completed = run_json(db_path, capsys, "door-maintenance", "complete", str(created["id"]))
    assert completed["status"] == "completed"
    code, _out, _err = run_captured(
        db_path, capsys, "door-maintenance", "check", "DOCK-1", "--at", f"{DAY}T09:00:00Z"
    )
    assert code == 0


def test_maintenance_cli_refusals(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(
        db_path,
        capsys,
        "door-maintenance",
        "create",
        "DOCK-9",
        f"{DAY}T06:00:00Z",
        f"{DAY}T18:00:00Z",
        "Leveller overhaul",
    )
    assert code == 3
    assert "dock door not found" in err
    code, _out, _err = run_captured(
        db_path,
        capsys,
        "door-maintenance",
        "create",
        "DOCK-1",
        f"{DAY}T18:00:00Z",
        f"{DAY}T06:00:00Z",
        "Leveller overhaul",
    )
    assert code == 2
    code, _out, _err = run_captured(db_path, capsys, "door-maintenance", "show", "999")
    assert code == 3
