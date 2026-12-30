"""Operator-chosen quality severities and planning assumptions.

Severity labels and planning durations/windows are site policy, so
omitting them must refuse rather than silently assuming a value.
"""

from __future__ import annotations

import copy
import sqlite3
from pathlib import Path

import pytest

from cli_helpers import run
from frostline import interchange, planning_schedule, quality, quality_actions
from frostline.errors import ValidationError
from frostline.quality_schema import apply_quality_schema
from helpers import seed_chamber

MINUTES = {
    "excursion": 11,
    "receipt": 22,
    "order_pick": 33,
    "order_ship": 44,
    "count": 55,
    "expiry_sweep": 66,
    "near_expiry": 77,
    "invoice_overdue": 88,
}


def test_quality_severity_must_be_chosen(conn: sqlite3.Connection) -> None:
    apply_quality_schema(conn)
    seed_chamber(conn, "FZ-01")
    with pytest.raises(ValidationError, match="severity_on_fail is required"):
        quality.create_checklist(
            conn,
            code="DAILY",
            name="Daily",
            items=[{"prompt": "Door seal intact"}],
        )
    quality.create_checklist(conn, code="DAILY", name="Daily")
    with pytest.raises(TypeError, match="severity_on_fail"):
        quality.add_checklist_item(conn, "DAILY", prompt="Floor dry")  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="severity"):
        quality_actions.raise_nonconformance(conn, title="Warm dock")  # type: ignore[call-arg]
    item = quality.add_checklist_item(conn, "DAILY", prompt="Floor dry", severity_on_fail="minor")
    assert item["items"][0]["severity_on_fail"] == "minor"
    ncr = quality_actions.raise_nonconformance(conn, title="Warm dock", severity="critical")
    assert ncr["severity"] == "critical"


def test_planning_assumptions_must_be_stated(conn: sqlite3.Connection) -> None:
    with pytest.raises(TypeError, match="doors"):
        planning_schedule.dock_schedule(conn)  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="minutes"):
        planning_schedule.task_queue(conn)  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="days"):
        planning_schedule.capacity_forecast(conn)  # type: ignore[call-arg]
    incomplete = {key: value for key, value in MINUTES.items() if key != "count"}
    with pytest.raises(ValidationError, match="count"):
        planning_schedule.task_queue(
            conn, count_due_days=9, expiry_within_days=6, minutes=incomplete
        )
    queue = planning_schedule.task_queue(
        conn, count_due_days=9, expiry_within_days=6, minutes=MINUTES
    )
    assert queue["summary"]["tasks"] == 0
    schedule = planning_schedule.dock_schedule(
        conn,
        doors=["D9"],
        inbound_minutes=70,
        outbound_minutes=35,
        day_start="07:00",
        day_end="17:00",
    )
    assert schedule["doors"] == ["D9"]
    assert planning_schedule.capacity_forecast(conn, days=3)["days"] == 3


def test_import_severity_missing_names_field_and_update_keeps_stored(
    conn: sqlite3.Connection,
) -> None:
    apply_quality_schema(conn)
    quality.create_checklist(
        conn,
        code="DAILY",
        name="Daily",
        items=[{"prompt": "Door seal intact", "severity_on_fail": "critical"}],
    )
    quality_actions.raise_nonconformance(conn, title="Warm dock", severity="minor")
    snapshot = interchange.export_snapshot(conn)

    blanked = copy.deepcopy(snapshot)
    blanked["quality_checklist_items"][0]["severity_on_fail"] = ""
    blanked["quality_nonconformances"][0]["severity"] = ""
    summary = interchange.import_snapshot(conn, blanked, on_conflict="update")
    assert summary["applied"] is True, summary["errors"]
    assert quality.get_checklist(conn, "DAILY")["items"][0]["severity_on_fail"] == "critical"
    assert quality.list_nonconformances(conn)[0]["severity"] == "minor"

    fresh_item = copy.deepcopy(snapshot)
    row = dict(fresh_item["quality_checklist_items"][0])
    row["position"] = 2
    row["severity_on_fail"] = ""
    fresh_item["quality_checklist_items"] = [row]
    fresh_item["counts"]["quality_checklist_items"] = 1
    summary = interchange.import_snapshot(conn, fresh_item, on_conflict="update")
    assert summary["applied"] is False
    assert any("severity_on_fail is required" in error["error"] for error in summary["errors"])

    fresh_ncr = copy.deepcopy(snapshot)
    ncr_row = dict(fresh_ncr["quality_nonconformances"][0])
    ncr_row["number"] = "NCR-2099-0001"
    ncr_row["severity"] = ""
    fresh_ncr["quality_nonconformances"] = [ncr_row]
    fresh_ncr["counts"]["quality_nonconformances"] = 1
    summary = interchange.import_snapshot(conn, fresh_ncr, on_conflict="update")
    assert summary["applied"] is False
    assert any("severity is required" in error["error"] for error in summary["errors"])


def test_cli_planning_and_quality_flags_required(tmp_path: Path) -> None:
    db_path = tmp_path / "warehouse.db"
    for argv in (
        ("plan", "dock"),
        ("plan", "tasks"),
        ("plan", "capacity"),
        ("quality", "checklist", "add-item", "DAILY", "--prompt", "Floor dry"),
        ("quality", "ncr", "raise", "--title", "Warm dock"),
    ):
        with pytest.raises(SystemExit) as exit_info:
            run(db_path, *argv)
        assert exit_info.value.code == 2
