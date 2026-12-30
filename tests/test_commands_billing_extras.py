"""CLI tests for credit, statement, dunning, and billing groups."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured as run
from cli_helpers import run_json
from frostline import db as db_module

NOW = "2026-01-01T00:00:00Z"


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    conn.execute(
        "INSERT INTO customers (code, name, email, billing_terms_days, created_at) "
        "VALUES ('ACME', 'Acme Foods', 'ops@acme.example', 30, ?)",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO products (customer_id, sku, name, created_at) "
        "VALUES (1, 'PEAS', 'Frozen peas', ?)",
        (NOW,),
    )
    conn.execute("INSERT INTO lots (product_id, lot_code, created_at) VALUES (1, 'L1', ?)", (NOW,))
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
        "VALUES ('receive', 1, 100, '2026-01-01T08:00:00Z')"
    )
    # A paid January invoice to credit against, and an overdue one to chase.
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, period_start, period_end, "
        "issued_at, due_at, subtotal_cents, tax_cents, total_cents, paid_cents, created_at) "
        "VALUES (1, 'INV-2026-0001', 'paid', '2026-01-01', '2026-01-31', "
        "'2026-01-05T09:00:00Z', '2026-02-04', 10000, 1000, 11000, 11000, ?)",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO invoice_lines (invoice_id, kind, description, amount_cents) "
        "VALUES (1, 'storage', 'Storage January', 10000)"
    )
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, period_start, period_end, "
        "issued_at, due_at, subtotal_cents, tax_cents, total_cents, paid_cents, created_at) "
        "VALUES (1, 'INV-2026-0002', 'overdue', '2026-01-01', '2026-01-31', "
        "'2026-01-06T09:00:00Z', '2026-01-10', 8000, 0, 8000, 0, ?)",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO invoice_lines (invoice_id, kind, description, amount_cents) "
        "VALUES (2, 'storage', 'Storage January', 8000)"
    )
    conn.commit()
    conn.close()
    return str(path)


def test_credit_issue_apply_balance_flow(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    note = run_json(
        db_path,
        capsys,
        "credit",
        "issue",
        "INV-2026-0001",
        "--amount",
        "30.00",
        "--reason",
        "Overbilled",
        "--at",
        "2026-01-10",
    )
    assert isinstance(note, dict)
    assert note["number"] == "CN-2026-0001"
    assert note["remaining_cents"] == 3000

    position = run_json(db_path, capsys, "credit", "balance", "ACME")
    assert isinstance(position, dict)
    assert position["open_balance_cents"] == 8000
    assert position["net_owed_cents"] == 5000

    applied = run_json(
        db_path,
        capsys,
        "credit",
        "apply",
        "CN-2026-0001",
        "INV-2026-0002",
        "--amount",
        "20.00",
    )
    assert isinstance(applied, dict)
    assert applied["status"] == "partially_applied"
    assert applied["invoice_balance_cents"] == 6000

    code, out, _err = run(db_path, capsys, "credit", "show", "CN-2026-0001")
    assert code == 0
    assert "CN-2026-0001" in out
    assert "Applications:" in out

    listing = run_json(db_path, capsys, "credit", "list", "--customer", "ACME")
    assert isinstance(listing, list)
    assert len(listing) == 1


def test_credit_line_issue_refund_and_void(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    note = run_json(
        db_path,
        capsys,
        "credit",
        "issue",
        "INV-2026-0001",
        "--line",
        "1:25.00",
        "--reason",
        "Wrong chamber",
    )
    assert isinstance(note, dict)
    assert note["amount_cents"] == 2500
    assert note["lines"][0]["invoice_line_id"] == 1

    refunded = run_json(
        db_path,
        capsys,
        "credit",
        "refund",
        note["number"],
        "--amount",
        "10.00",
        "--reference",
        "BNK-1",
    )
    assert isinstance(refunded, dict)
    assert refunded["remaining_cents"] == 1500

    code, _out, err = run(db_path, capsys, "credit", "void", note["number"])
    assert code != 0
    assert "cannot be voided" in err

    code, _out, err = run(
        db_path,
        capsys,
        "credit",
        "issue",
        "INV-2026-0001",
        "--line",
        "bogus",
        "--reason",
        "x",
    )
    assert code != 0
    assert "--line must look like" in err


def test_statement_cli_text_and_json(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(
        db_path,
        capsys,
        "statement",
        "show",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert code == 0, err
    assert "Statement for Acme Foods (ACME)" in out
    assert "Closing balance" in out
    assert "190.00" in out  # 110.00 + 80.00 invoiced, nothing paid in period

    statement = run_json(
        db_path,
        capsys,
        "statement",
        "show",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert isinstance(statement, dict)
    assert statement["closing_balance_cents"] == 19000
    assert len(statement["entries"]) == 2


def test_dunning_cli_flow(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # The site's collections policy is stated on every call; there are
    # no built-in thresholds. INV-2026-0002 fell due 2026-01-10, so at
    # 2026-02-15 it is 36 days overdue: past this site's final line.
    policy = (
        "--reminder-days",
        "1",
        "--warning-days",
        "14",
        "--final-days",
        "30",
        "--cooldown",
        "7",
    )
    report = run_json(db_path, capsys, "dunning", "list", "--as-of", "2026-02-15", *policy)
    assert isinstance(report, dict)
    assert report["reminder_days"] == 1
    assert report["warning_days"] == 14
    assert report["final_days"] == 30
    assert report["customers"][0]["customer_code"] == "ACME"
    assert report["customers"][0]["level"] == "final"

    notice = run_json(
        db_path,
        capsys,
        "dunning",
        "record",
        "ACME",
        "--as-of",
        "2026-02-15",
        "--actor",
        "sam",
        *policy,
    )
    assert isinstance(notice, dict)
    assert notice["level"] == "final"
    assert notice["actor"] == "sam"

    code, out, _err = run(db_path, capsys, "dunning", "list", "--as-of", "2026-02-16", *policy)
    assert code == 0
    assert "1 customer(s) in cooldown" in out

    history = run_json(db_path, capsys, "dunning", "history", "--customer", "ACME")
    assert isinstance(history, list)
    assert len(history) == 1


def test_billing_prorate_and_run_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(
        db_path,
        capsys,
        "rate",
        "add",
        "--name",
        "Old",
        "--customer",
        "ACME",
        "--from",
        "2026-01-01",
        "--storage",
        "0.10",
        "--receiving",
        "0.50",
        "--tax-bps",
        "1000",
    )
    run_json(
        db_path,
        capsys,
        "rate",
        "add",
        "--name",
        "New",
        "--customer",
        "ACME",
        "--from",
        "2026-01-16",
        "--storage",
        "0.20",
        "--receiving",
        "0.50",
        "--tax-bps",
        "1000",
    )
    preview = run_json(
        db_path,
        capsys,
        "billing",
        "prorate-preview",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert isinstance(preview, dict)
    assert preview["prorated"] is True
    assert len(preview["segments"]) == 2

    code, out, err = run(
        db_path,
        capsys,
        "billing",
        "prorate-preview",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert code == 0, err
    assert "Segments:" in out

    # The seeded January invoices overlap the run period, so the run
    # reports the overlap instead of double-billing.
    result = run_json(
        db_path,
        capsys,
        "billing",
        "run",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
        "--dry-run",
    )
    assert isinstance(result, dict)
    assert result["outcomes"][0]["outcome"] == "would_generate"

    result = run_json(
        db_path, capsys, "billing", "run", "--start", "2026-01-01", "--end", "2026-01-31"
    )
    assert isinstance(result, dict)
    assert result["outcomes"][0]["outcome"] == "skipped_overlap"

    generated = run_json(
        db_path,
        capsys,
        "billing",
        "prorate-generate",
        "ACME",
        "--start",
        "2026-02-01",
        "--end",
        "2026-02-28",
    )
    assert isinstance(generated, dict)
    assert generated["status"] == "draft"
    assert generated["period_start"] == "2026-02-01"
