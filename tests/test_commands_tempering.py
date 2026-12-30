"""CLI tests for the tempering command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.tempering_schema import apply_tempering_schema
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_tempering_schema(conn)
    seed_chamber(
        conn,
        "BLAST-1",
        kind="blast",
        temp_min_milli=-40_000,
        temp_max_milli=-30_000,
        target_milli=-35_000,
    )
    freezer_id = seed_chamber(conn, "FZ-01")
    location_id = seed_location(conn, freezer_id, "FZ-01-A1")
    customer_id = seed_customer(conn, "ACME")
    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "LOT-1")
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=100)
    conn.close()
    return str(path)


def schedule(db_path: str, capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    job = run_json(
        db_path,
        capsys,
        "tempering",
        "schedule",
        "--kind",
        "blast_freeze",
        "--chamber",
        "BLAST-1",
        "--target",
        "-18",
        "--planned-minutes",
        "240",
        "--start-at",
        "2026-12-20T06:00:00Z",
        "--rate-cents-per-unit-hour",
        "12",
        "--line",
        "ACME:PEAS:LOT-1:40",
    )
    assert isinstance(job, dict)
    return job


def test_tempering_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    job = schedule(db_path, capsys)
    number = str(job["number"])
    assert job["status"] == "scheduled"
    assert job["total_units"] == 40

    started = run_json(
        db_path, capsys, "tempering", "start", number, "--at", "2026-12-20T06:00:00Z"
    )
    assert started["status"] == "running"  # type: ignore[index]

    done = run_json(
        db_path,
        capsys,
        "tempering",
        "complete",
        number,
        "--achieved",
        "-19.5",
        "--at",
        "2026-12-20T08:00:00Z",
    )
    assert done["status"] == "completed"  # type: ignore[index]
    assert done["charge_cents"] == 40 * 12 * 2  # type: ignore[index]

    shown = run_json(db_path, capsys, "tempering", "show", number)
    assert shown["lines"][0]["lot_code"] == "LOT-1"  # type: ignore[index]

    listed = run_json(db_path, capsys, "tempering", "list", "--status", "completed")
    assert [row["number"] for row in listed] == [number]  # type: ignore[union-attr]

    report = run_json(
        db_path,
        capsys,
        "tempering",
        "report",
        "--from",
        "2026-12-20",
        "--to",
        "2026-12-20",
    )
    assert report["completed"] == 1  # type: ignore[index]
    assert report["chambers"][0]["chamber_code"] == "BLAST-1"  # type: ignore[index]
    assert report["overdue"] == []  # type: ignore[index]


def test_limit_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    shown = run_json(db_path, capsys, "tempering", "limit", "BLAST-1")
    assert shown["max_concurrent_jobs"] == 1  # type: ignore[index]
    assert shown["configured"] is False  # type: ignore[index]
    updated = run_json(db_path, capsys, "tempering", "limit", "BLAST-1", "--max-jobs", "3")
    assert updated["max_concurrent_jobs"] == 3  # type: ignore[index]
    assert updated["configured"] is True  # type: ignore[index]


def test_fail_and_cancel_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    first = schedule(db_path, capsys)
    cancelled = run_json(
        db_path,
        capsys,
        "tempering",
        "cancel",
        str(first["number"]),
        "--reason",
        "plan changed",
    )
    assert cancelled["status"] == "cancelled"  # type: ignore[index]

    second = schedule(db_path, capsys)
    run_json(
        db_path,
        capsys,
        "tempering",
        "start",
        str(second["number"]),
        "--at",
        "2026-12-20T06:00:00Z",
    )
    failed = run_json(
        db_path,
        capsys,
        "tempering",
        "fail",
        str(second["number"]),
        "--reason",
        "compressor trip",
        "--at",
        "2026-12-20T07:00:00Z",
    )
    assert failed["status"] == "failed"  # type: ignore[index]
    assert failed["quality_hold"] is True  # type: ignore[index]


def test_cli_errors_have_typed_exit_codes(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Wrong chamber kind for a blast job: validation error.
    assert (
        run(
            db_path,
            "tempering",
            "schedule",
            "--kind",
            "blast_freeze",
            "--chamber",
            "FZ-01",
            "--target",
            "-18",
            "--planned-minutes",
            "240",
            "--start-at",
            "2026-12-20T06:00:00Z",
            "--line",
            "ACME:PEAS:LOT-1:40",
        )
        == 2
    )
    capsys.readouterr()
    # Malformed line spec: validation error.
    assert (
        run(
            db_path,
            "tempering",
            "schedule",
            "--kind",
            "blast_freeze",
            "--chamber",
            "BLAST-1",
            "--target",
            "-18",
            "--planned-minutes",
            "240",
            "--start-at",
            "2026-12-20T06:00:00Z",
            "--line",
            "ACME:PEAS:40",
        )
        == 2
    )
    capsys.readouterr()
    # Both temperature forms at once: validation error.
    assert (
        run(
            db_path,
            "tempering",
            "schedule",
            "--kind",
            "blast_freeze",
            "--chamber",
            "BLAST-1",
            "--target",
            "-18",
            "--target-milli",
            "-18000",
            "--planned-minutes",
            "240",
            "--start-at",
            "2026-12-20T06:00:00Z",
            "--line",
            "ACME:PEAS:LOT-1:40",
        )
        == 2
    )
    capsys.readouterr()
    # Unknown job: not found.
    assert run(db_path, "tempering", "show", "JOB-2026-9999") == 3
    capsys.readouterr()
