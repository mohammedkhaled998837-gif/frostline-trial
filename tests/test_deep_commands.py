"""Deep CLI tests: exit-code ladder, error format, JSON shapes.

Round-4 test-density unit. Every command group gets its distinct
failure pinned: validation (2), not found (3), conflict (4), state
(5), insufficient stock (6), capacity (7), database (8), plus
argparse SystemExit behavior and empty-database JSON shapes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from frostline.cli import main


@pytest.fixture(autouse=True)
def no_log_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("FROSTLINE_LOG_LEVEL", "FROSTLINE_LOG_FORMAT", "FROSTLINE_LOG_FILE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def db(tmp_path: Path) -> str:
    return str(tmp_path / "warehouse.db")


def run(db: str, *args: str) -> int:
    return main(["--db", db, *args])


def run_json(db: str, capsys: pytest.CaptureFixture[str], *args: str) -> object:
    assert run(db, *args, "--json") == 0
    return json.loads(capsys.readouterr().out)


# -- global behavior ----------------------------------------------------------


def test_no_command_prints_help_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    captured = capsys.readouterr()
    assert "usage: frostline" in captured.out
    assert captured.err == ""


def test_group_without_leaf_exit_2(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db, "chamber") == 2
    assert "usage: frostline" in capsys.readouterr().out
    assert run(db, "quality", "checklist") == 2


def test_help_and_version_exit_zero(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    assert "usage: frostline" in capsys.readouterr().out
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert capsys.readouterr().out.startswith("frostline ")


def test_argparse_errors_are_systemexit_2_on_stderr(
    db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    for argv in (
        ["--db", db, "nosuchcommand"],
        ["--db", db, "chamber", "list", "--bogus-flag"],
        ["--db", db, "customer", "show"],  # missing positional
        ["--db", db, "stock", "add", "--lot-id", "x"],
    ):
        with pytest.raises(SystemExit) as excinfo:
            main(argv)
        assert excinfo.value.code == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "usage:" in captured.err


def test_json_flag_before_and_after_subcommand(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", db, "--json", "chamber", "list"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert main(["--db", db, "chamber", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_actor_after_subcommand_lands_in_audit(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(db, "customer", "add", "ACME", "--name", "Acme", "--terms-days", "30", "--actor", "sam")
        == 0
    )
    capsys.readouterr()
    payload = run_json(db, capsys, "audit", "list")
    events = payload["entries"]
    assert events
    assert all(event["actor"] == "sam" for event in events)


def test_error_format_stderr_only_even_in_json_mode(
    db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(db, "customer", "show", "NOPE", "--json") == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "error: customer not found: 'NOPE'\n"


def test_human_empty_table_says_no_rows(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db, "chamber", "list") == 0
    out = capsys.readouterr().out
    assert "(no rows)" in out


# -- empty-database JSON shapes -------------------------------------------------


def test_empty_list_shapes(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    for args in (
        ("customer", "list"),
        ("order", "list"),
        ("invoice", "list"),
        ("credit", "list"),
        ("payment", "list"),
        ("report", "occupancy"),
        ("expiry", "near"),
        ("damage", "quarantine"),
        ("count", "due"),
        ("sensor", "calibration-due"),
    ):
        assert run_json(db, capsys, *args) == [], args


def test_empty_dashboard_and_doctor_shapes(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    dashboard = run_json(db, capsys, "report", "dashboard", "--date", "2026-12-26")
    assert isinstance(dashboard, dict)
    assert dashboard["date"] == "2026-12-26"
    assert dashboard["critical_excursions"] == 0
    assert dashboard["capacity_units"] == 0
    doctor = run_json(db, capsys, "doctor")
    assert isinstance(doctor, dict)
    assert doctor["ok"] is True
    assert doctor["error_count"] == 0
    assert doctor["findings"] == []
    assert doctor["schema_version"] == doctor["supported_schema_version"]


def test_empty_movement_verify_and_plan_tasks(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    verify = run_json(db, capsys, "movement", "verify")
    assert verify == {"drifted": [], "lots_checked": 0, "lots_with_drift": 0, "ok": True}
    tasks = run_json(
        db,
        capsys,
        "plan",
        "tasks",
        "--as-of",
        "2026-12-26",
        "--count-due-days",
        "30",
        "--expiry-within-days",
        "14",
        "--excursion-minutes",
        "20",
        "--receipt-minutes",
        "45",
        "--order-pick-minutes",
        "30",
        "--order-ship-minutes",
        "15",
        "--count-minutes",
        "25",
        "--expiry-sweep-minutes",
        "30",
        "--near-expiry-minutes",
        "15",
        "--invoice-overdue-minutes",
        "10",
    )
    assert isinstance(tasks, dict)
    assert tasks["tasks"] == []
    assert tasks["summary"] == {"by_type": {}, "estimated_minutes": 0, "tasks": 0}


def test_empty_monitor_compliance_window(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    report = run_json(
        db,
        capsys,
        "monitor",
        "compliance",
        "--from",
        "2026-12-20T00:00:00Z",
        "--to",
        "2026-12-27T00:00:00Z",
        "--max-gap-minutes",
        "60",
    )
    assert isinstance(report, dict)
    assert report["chambers"] == []
    assert report["max_gap_minutes"] == 60
    assert report["activation_energy_kj_per_mol"] == 83.144
    assert report["window"] == {"since": "2026-12-20T00:00:00Z", "until": "2026-12-27T00:00:00Z"}


def test_empty_dunning_and_aging_shapes(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    dunning = run_json(
        db,
        capsys,
        "dunning",
        "list",
        "--as-of",
        "2026-12-26",
        "--reminder-days",
        "1",
        "--warning-days",
        "14",
        "--final-days",
        "30",
        "--cooldown",
        "7",
    )
    assert isinstance(dunning, dict)
    assert dunning["customers"] == []
    assert dunning["suppressed_count"] == 0
    assert dunning["cooldown_days"] == 7
    aging = run_json(db, capsys, "credit", "aging", "--as-of", "2026-12-26")
    assert isinstance(aging, dict)
    assert aging["customers"] == []
    assert aging["totals"]["unapplied_credit_cents"] == 0
    assert aging["totals"]["net_total_cents"] == 0


def test_empty_lot_expiring_and_feed_shapes(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    expiring = run_json(db, capsys, "lot", "expiring", "--today", "2026-12-26")
    assert expiring == {
        "expired": [],
        "expired_units": 0,
        "expiring": [],
        "expiring_units": 0,
        "today": "2026-12-26",
        "within_days": 30,
    }
    feed = run_json(db, capsys, "feed", "stock-changes", "2026-01-01")
    assert isinstance(feed, dict)
    assert feed["change_count"] == 0
    assert feed["changes"] == []
    assert feed["shipped_units"] == 0
    assert feed["since"] == "2026-01-01T00:00:00Z"


def test_snapshot_and_csv_export_smoke(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    snapshot = run_json(db, capsys, "snapshot", "export")
    assert isinstance(snapshot, dict)
    assert snapshot["counts"]["customers"] == 0
    assert run(db, "export", "customers") == 0
    header = capsys.readouterr().out.splitlines()[0]
    assert header == "code,name,email,phone,billing_terms_days,credit_limit_cents,status,created_at"


# -- exit-code ladder -------------------------------------------------------------


def test_validation_exit_2_cases(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    cases = (
        (
            "chamber",
            "add",
            "FZ-01",
            "--name",
            "F",
            "--kind",
            "freezer",
            "--min-temp",
            "-10",
            "--max-temp",
            "-20",
            "--target-temp",
            "-15",
            "--severity-minor-limit",
            "2",
            "--severity-major-limit",
            "5",
            "--severity-sustained-minutes",
            "240",
        ),
        ("order", "create", "ORD-1", "--customer", "ACME", "--line", "BADLINE"),
        ("receipt", "create", "RCV-1", "--customer", "ACME", "--line", "ONLYTWO:5"),
        (
            "plan",
            "dock",
            "--doors",
            "D1,D1",
            "--inbound-minutes",
            "60",
            "--outbound-minutes",
            "45",
            "--day-start",
            "06:00",
            "--day-end",
            "18:00",
        ),
        ("expiry", "dispose-expired"),
        ("credit", "issue", "INV-1", "--amount", "abc", "--reason", "x"),
    )
    for args in cases:
        assert run(db, *args) == 2, args
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("error: "), args


def test_missing_file_exit_2_cases(
    db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = str(tmp_path / "nope.csv")
    for args in (
        ("import", "customers", missing),
        ("feed", "shipments-parse", missing),
        ("monitor", "alerts", "--rules", missing),
    ):
        assert run(db, *args) == 2, args
        assert "error: " in capsys.readouterr().err


def test_not_found_exit_3_per_group(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    cases = (
        ("chamber", "show", "NOPE"),
        ("invoice", "show", "INV-NOPE"),
        ("credit", "show", "CN-NOPE"),
        ("order", "show", "ORD-NOPE"),
        ("receipt", "show", "RCV-NOPE"),
        ("site", "show", "NOPE"),
        ("count", "show", "999"),
        ("label", "location", "NOPE"),
        ("label", "lot", "ACME", "X", "Y"),
    )
    for args in cases:
        assert run(db, *args) == 3, args
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "not found" in captured.err, args


def test_conflict_exit_4_duplicate_customer(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db, "customer", "add", "ACME", "--name", "Acme", "--terms-days", "30") == 0
    capsys.readouterr()
    assert run(db, "customer", "add", "ACME", "--name", "Again", "--terms-days", "30") == 4
    assert "already exists" in capsys.readouterr().err


def test_state_exit_5_closed_customer_cannot_reactivate(
    db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(db, "customer", "add", "ACME", "--name", "Acme", "--terms-days", "30") == 0
    assert run(db, "customer", "status", "ACME", "closed") == 0
    capsys.readouterr()
    assert run(db, "customer", "status", "ACME", "active") == 5
    assert "cannot be undone" in capsys.readouterr().err


def seed_stocked_warehouse(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db,
            "chamber",
            "add",
            "FZ-01",
            "--name",
            "Freezer",
            "--kind",
            "freezer",
            "--min-temp",
            "-25",
            "--max-temp",
            "-18",
            "--target-temp",
            "-21",
            "--severity-minor-limit",
            "2",
            "--severity-major-limit",
            "5",
            "--severity-sustained-minutes",
            "240",
        )
        == 0
    )
    assert run(db, "location", "add", "A-01", "--chamber", "FZ-01", "--capacity", "10") == 0
    assert run(db, "customer", "add", "ACME", "--name", "Acme", "--terms-days", "30") == 0
    assert (
        run(
            db,
            "product",
            "add",
            "ACME",
            "PEAS",
            "--name",
            "Peas",
            "--temp-class",
            "frozen",
            "--allowed-chamber-kinds",
            "freezer,blast",
        )
        == 0
    )
    assert (
        run(
            db,
            "lot",
            "add",
            "--customer",
            "ACME",
            "--sku",
            "PEAS",
            "--lot-code",
            "LOT-1",
            "--expiry",
            "2027-06-30",
        )
        == 0
    )
    capsys.readouterr()


def test_insufficient_stock_exit_6(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_stocked_warehouse(db, capsys)
    assert (
        run(
            db,
            "stock",
            "add",
            "--lot-id",
            "1",
            "--location",
            "A-01",
            "--qty",
            "5",
            "--kind",
            "opening",
            "--reference",
            "OPEN-1",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run(
            db,
            "stock",
            "plan-fefo",
            "--customer",
            "ACME",
            "--sku",
            "PEAS",
            "--qty",
            "6",
            "--today",
            "2026-12-26",
        )
        == 6
    )
    assert "error: " in capsys.readouterr().err
    # Exact-fit plan succeeds and is pure (repeatable).
    plan = run_json(
        db,
        capsys,
        "stock",
        "plan-fefo",
        "--customer",
        "ACME",
        "--sku",
        "PEAS",
        "--qty",
        "5",
        "--today",
        "2026-12-26",
    )
    assert isinstance(plan, dict)
    assert plan["allocated_units"] == 5
    assert plan["shortfall_units"] == 0
    assert plan["lines"][0]["qty_units"] == 5


def test_capacity_exit_7(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_stocked_warehouse(db, capsys)
    assert (
        run(
            db,
            "stock",
            "add",
            "--lot-id",
            "1",
            "--location",
            "A-01",
            "--qty",
            "10",
            "--kind",
            "opening",
            "--reference",
            "OPEN-1",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run(
            db,
            "stock",
            "add",
            "--lot-id",
            "1",
            "--location",
            "A-01",
            "--qty",
            "1",
            "--kind",
            "opening",
            "--reference",
            "OPEN-2",
        )
        == 7
    )
    assert "error: " in capsys.readouterr().err


def test_database_exit_8_directory_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", str(tmp_path), "chamber", "list"]) == 8
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: cannot open database")


def test_corrupt_database_is_clean_exit_8(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # BUG (round 4, reported to builder): connect() wraps sqlite3.connect
    # but the PRAGMA setup runs outside the try, so a corrupt file raises
    # raw sqlite3.DatabaseError with a traceback instead of exit 8.
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a database at all" * 100)
    assert main(["--db", str(corrupt), "chamber", "list"]) == 8
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")


def test_backup_restore_missing_file_exit_8(
    db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(db, "backup", "restore", str(tmp_path / "nope.db")) == 8
    assert "refusing to restore" in capsys.readouterr().err


def test_billing_run_dry_run_closed_customer_shape(
    db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(db, "customer", "add", "ACME", "--name", "Acme", "--terms-days", "30") == 0
    assert run(db, "customer", "status", "ACME", "closed") == 0
    capsys.readouterr()
    result = run_json(
        db,
        capsys,
        "billing",
        "run",
        "--start",
        "2026-12-01",
        "--end",
        "2026-12-31",
        "--dry-run",
    )
    assert isinstance(result, dict)
    assert result["counts"] == {"skipped_inactive": 1}
    assert result["outcomes"][0]["detail"] == "customer is closed"
