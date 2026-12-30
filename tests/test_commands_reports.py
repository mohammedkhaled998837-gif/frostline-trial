"""CLI surface for report/export/import/backup/doctor/audit commands."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli_helpers import run
from frostline import db as db_module
from frostline.cli import main


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    conn.executescript(
        """
        INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli,
            target_milli, created_at) VALUES
            (1, 'FZ1', 'Freezer 1', 'freezer', -25000, -18000, -21000, '2026-01-01T00:00:00Z');
        INSERT INTO locations (id, chamber_id, code, capacity_units, created_at) VALUES
            (1, 1, 'FZ1-A01', 100, '2026-01-01T00:00:00Z');
        INSERT INTO customers (id, code, name, created_at) VALUES
            (1, 'ACME', 'Acme Foods', '2026-01-01T00:00:00Z');
        INSERT INTO products (id, customer_id, sku, name, weight_grams, created_at) VALUES
            (1, 1, 'PEAS', 'Frozen peas', 2000, '2026-01-01T00:00:00Z');
        INSERT INTO lots (id, product_id, lot_code, expiry_date, created_at) VALUES
            (1, 1, 'LOT1', '2027-03-01', '2026-01-01T00:00:00Z');
        INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, updated_at) VALUES
            (1, 1, 40, 10, '2026-12-26T00:00:00Z');
        INSERT INTO audit_log (actor, action, entity, entity_id, created_at) VALUES
            ('sam', 'chamber.create', 'chamber', '1', '2026-12-25T09:00:00Z');
        """
    )
    conn.commit()
    conn.close()
    return path


def test_report_dashboard_json(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "report", "dashboard", "--json") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["units_on_hand"] == 40
    assert payload["occupancy_percent"] == 40.0


def test_report_dashboard_human(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "report", "dashboard") == 0
    out = capsys.readouterr().out
    assert "units_on_hand" in out
    assert "chambers_by_status.active" in out


def test_report_occupancy_and_valuation(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "report", "occupancy") == 0
    assert "FZ1" in capsys.readouterr().out
    assert run(db_path, "report", "valuation", "--json") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["by_customer"][0]["customer_code"] == "ACME"
    assert payload["by_customer"][0]["weight_kg"] == 80.0


def test_report_statement_and_windows(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "report", "statement", "ACME") == 0
    out = capsys.readouterr().out
    assert "ACME Acme Foods: 40 units" in out
    assert (
        run(db_path, "report", "compliance", "--from", "2026-12-20", "--to", "2026-12-26", "--json")
        == 0
    )
    assert json.loads(capsys.readouterr().out)["chambers"][0]["chamber_code"] == "FZ1"
    assert run(db_path, "report", "throughput", "--from", "2026-12-24", "--to", "2026-12-26") == 0
    assert "Totals:" in capsys.readouterr().out


def test_report_statement_unknown_customer(
    db_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(db_path, "report", "statement", "NOPE") == 3
    assert "customer not found" in capsys.readouterr().err


def test_export_stdout_and_file(
    db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(db_path, "export", "customers") == 0
    assert "ACME,Acme Foods" in capsys.readouterr().out
    target = tmp_path / "stock.csv"
    assert run(db_path, "export", "stock", "--out", str(target), "--json") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["rows"] == 1
    assert "LOT1" in target.read_text(encoding="utf-8")


def test_import_via_cli_and_failure_exit_code(
    db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = tmp_path / "customers.csv"
    # Payment terms come from the customer agreement; import refuses
    # to assume them for a new customer.
    good.write_text("code,name,billing_terms_days\nBETA,Beta Dairy,30\n", encoding="utf-8")
    assert run(db_path, "import", "customers", str(good), "--json") == 0
    assert json.loads(capsys.readouterr().out)["created"] == 1

    bad = tmp_path / "bad.csv"
    bad.write_text(
        "code,name,email,billing_terms_days\nGAMMA,Gamma,not-an-email,30\n",
        encoding="utf-8",
    )
    assert run(db_path, "import", "customers", str(bad), "--json") == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["applied"] is False
    assert summary["errors"][0]["row"] == 2

    # --skip-errors applies the good rows; a file where every row
    # failed entered nothing, so it still reports failure instead
    # of claiming the import applied.
    assert run(db_path, "import", "customers", str(bad), "--skip-errors", "--json") == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["applied"] is False
    assert summary["created"] == 0

    mixed = tmp_path / "mixed.csv"
    mixed.write_text(
        "code,name,email,billing_terms_days\n"
        "DELTA,Delta Dairy,delta@example.com,30\n"
        "GAMMA,Gamma,not-an-email,30\n",
        encoding="utf-8",
    )
    assert run(db_path, "import", "customers", str(mixed), "--skip-errors", "--json") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["applied"] is True
    assert summary["created"] == 1
    assert summary["errors"][0]["row"] == 3


def test_backup_create_list_restore_via_cli(
    db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    backup_dir = tmp_path / "backups"
    assert run(db_path, "backup", "create", "--dir", str(backup_dir), "--json") == 0
    manifest = json.loads(capsys.readouterr().out)
    assert Path(manifest["path"]).is_file()

    assert run(db_path, "backup", "list", "--dir", str(backup_dir)) == 0
    assert Path(manifest["path"]).name in capsys.readouterr().out

    conn = db_module.connect(db_path)
    conn.execute("DELETE FROM stock")
    conn.commit()
    conn.close()
    assert run(db_path, "backup", "restore", manifest["path"], "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert Path(result["safety_copy"]).is_file()
    conn = db_module.connect(db_path)
    try:
        assert conn.execute("SELECT qty_units FROM stock").fetchone()[0] == 40
    finally:
        conn.close()


def test_doctor_exit_codes(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "doctor") == 0
    assert "Healthy" in capsys.readouterr().out

    conn = db_module.connect(db_path)
    conn.execute(
        "INSERT INTO sensors (id, chamber_id, code, created_at) "
        "VALUES (1, 1, 'FZ1-S1', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO excursions (chamber_id, sensor_id, started_at, peak_milli, direction, "
        "severity, status) VALUES (1, 1, '2026-12-26T00:00:00Z', -5000, 'above', "
        "'critical', 'open')"
    )
    conn.commit()
    conn.close()
    assert run(db_path, "doctor", "--json") == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error_count"] >= 1


def test_audit_list_and_export(
    db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(db_path, "audit", "list", "--entity", "chamber") == 0
    out = capsys.readouterr().out
    assert "chamber.create" in out

    target = tmp_path / "audit.csv"
    assert run(db_path, "audit", "export", str(target), "--json") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["rows"] >= 1
    assert "chamber.create" in target.read_text(encoding="utf-8")


def test_export_json_stdout(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "export", "customers", "--json") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["entity"] == "customers"
    assert "ACME" in payload["csv"]


def test_statement_all_and_doctor_human_findings(
    db_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(db_path, "report", "statement") == 0
    assert "ACME" in capsys.readouterr().out
    conn = db_module.connect(db_path)
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, subtotal_cents, tax_cents, "
        "total_cents, paid_cents, created_at) VALUES "
        "(1, 'INV1', 'overdue', 1000, 0, 1000, 0, '2026-11-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    assert run(db_path, "doctor") == 0  # warning only
    out = capsys.readouterr().out
    assert "invoice_overdue" in out
    assert "0 error(s), 1 warning(s)" in out


def test_restore_over_memory_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", ":memory:", "backup", "restore", "whatever.db"]) == 2
    assert "in-memory" in capsys.readouterr().err
