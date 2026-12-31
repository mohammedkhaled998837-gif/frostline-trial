"""CLI tests for the rate, invoice, and payment command groups."""

from __future__ import annotations

import sqlite3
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
        "INSERT INTO customers (code, name, billing_terms_days, created_at) "
        "VALUES ('ACME', 'Acme Foods', 30, ?)",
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
    conn.commit()
    conn.close()
    return str(path)


def add_rate(db_path: str, capsys: pytest.CaptureFixture[str]) -> dict:
    card = run_json(
        db_path,
        capsys,
        "rate",
        "add",
        "--name",
        "Standard",
        "--from",
        "2026-01-01",
        "--storage",
        "0.10",
        "--receiving",
        "0.50",
        "--picking",
        "0.30",
        "--shipping",
        "5.00",
        "--tax-bps",
        "1000",
    )
    assert isinstance(card, dict)
    return card


def test_rate_add_list_resolve_deactivate(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    card = add_rate(db_path, capsys)
    assert card["storage_cents_per_unit_day"] == 10
    assert card["scope"] == "default"

    cards = run_json(db_path, capsys, "rate", "list", "--active")
    assert isinstance(cards, list)
    assert [c["name"] for c in cards] == ["Standard"]

    resolved = run_json(db_path, capsys, "rate", "resolve", "acme", "--on", "2026-01-15")
    assert isinstance(resolved, dict)
    assert resolved["id"] == card["id"]

    code, out, _ = run(db_path, capsys, "rate", "show", str(card["id"]))
    assert code == 0
    assert "Standard" in out

    deactivated = run_json(db_path, capsys, "rate", "deactivate", str(card["id"]))
    assert isinstance(deactivated, dict)
    assert deactivated["active"] is False

    code, _, err = run(db_path, capsys, "rate", "resolve", "ACME", "--on", "2026-01-15")
    assert code != 0
    assert "no active rate card" in err


def test_invoice_lifecycle_end_to_end(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    add_rate(db_path, capsys)

    preview = run_json(
        db_path,
        capsys,
        "invoice",
        "preview",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert isinstance(preview, dict)
    # 100 units * 31 days * 10c storage + 100 * 50c receiving.
    assert preview["unit_days"] == 3100
    assert preview["subtotal_cents"] == 31000 + 5000
    assert preview["total_cents"] == 39600

    invoice = run_json(
        db_path,
        capsys,
        "invoice",
        "generate",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert isinstance(invoice, dict)
    number = invoice["number"]
    assert number == "INV-2026-0001"
    assert invoice["status"] == "draft"

    code, _, err = run(
        db_path,
        capsys,
        "invoice",
        "generate",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert code != 0
    assert "already covers" in err

    adjusted = run_json(
        db_path,
        capsys,
        "invoice",
        "adjust",
        number,
        "-6.00",
        "--description",
        "Damaged case credit",
    )
    assert isinstance(adjusted, dict)
    assert adjusted["subtotal_cents"] == 35400
    assert adjusted["total_cents"] == 38940

    issued = run_json(db_path, capsys, "invoice", "issue", number, "--at", "2026-02-01")
    assert isinstance(issued, dict)
    assert issued["status"] == "issued"
    assert issued["due_at"] == "2026-03-03"

    code, out, _ = run(db_path, capsys, "invoice", "show", number)
    assert code == 0
    assert "storage" in out
    assert "USD 389.40" in out

    payment = run_json(
        db_path,
        capsys,
        "payment",
        "add",
        number,
        "100.00",
        "--method",
        "card",
        "--reference",
        "TXN-1",
        "--at",
        "2026-02-10",
    )
    assert isinstance(payment, dict)
    assert payment["balance_cents"] == 28940

    code, _, err = run(db_path, capsys, "payment", "add", number, "999.99")
    assert code != 0
    assert "exceeds the balance" in err

    balance = run_json(db_path, capsys, "invoice", "balance", "ACME")
    assert isinstance(balance, dict)
    assert balance["open_balance_cents"] == 28940

    settled = run_json(db_path, capsys, "payment", "add", number, "289.40")
    assert isinstance(settled, dict)
    assert settled["invoice_status"] == "paid"

    payments = run_json(db_path, capsys, "payment", "list", "--customer", "ACME")
    assert isinstance(payments, list)
    assert len(payments) == 2

    listed = run_json(db_path, capsys, "invoice", "list", "--status", "paid")
    assert isinstance(listed, list)
    assert [row["number"] for row in listed] == [number]


def test_overdue_aging_and_revenue_commands(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    add_rate(db_path, capsys)
    invoice = run_json(
        db_path,
        capsys,
        "invoice",
        "generate",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert isinstance(invoice, dict)
    run_json(db_path, capsys, "invoice", "issue", invoice["number"], "--at", "2026-02-01")

    overdue = run_json(db_path, capsys, "invoice", "overdue", "--as-of", "2026-04-01")
    assert isinstance(overdue, list)
    assert overdue[0]["days_overdue"] == 29

    sweep = run_json(db_path, capsys, "invoice", "overdue-sweep", "--as-of", "2026-04-01")
    assert isinstance(sweep, dict)
    assert sweep["marked"] == 1

    aging = run_json(db_path, capsys, "invoice", "aging", "--as-of", "2026-04-01")
    assert isinstance(aging, dict)
    assert aging["totals"]["days_1_30"] == invoice["total_cents"]

    code, out, _ = run(db_path, capsys, "invoice", "aging", "--as-of", "2026-04-01")
    assert code == 0
    assert "TOTAL" in out

    revenue = run_json(
        db_path,
        capsys,
        "invoice",
        "revenue",
        "--from-month",
        "2026-02",
        "--to-month",
        "2026-02",
    )
    assert isinstance(revenue, dict)
    assert revenue["by_kind"]["storage"] == 31000
    assert revenue["tax_cents"] == 3600

    code, out, _ = run(db_path, capsys, "invoice", "balance")
    assert code == 0
    assert "ACME" in out


def test_human_readable_tables(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    add_rate(db_path, capsys)

    code, out, _ = run(db_path, capsys, "rate", "list")
    assert code == 0
    assert "Standard" in out
    assert "default" in out

    code, out, _ = run(
        db_path,
        capsys,
        "invoice",
        "preview",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert code == 0
    assert "storage" in out
    assert "USD 396.00" in out

    invoice = run_json(
        db_path,
        capsys,
        "invoice",
        "generate",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert isinstance(invoice, dict)
    run_json(db_path, capsys, "invoice", "issue", invoice["number"], "--at", "2026-02-01")

    code, out, _ = run(db_path, capsys, "invoice", "revenue")
    assert code == 0
    assert "2026-02" in out
    assert "Total before tax: USD 360.00" in out

    code, out, _ = run(db_path, capsys, "invoice", "list")
    assert code == 0
    assert invoice["number"] in out


def test_void_and_error_paths(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    add_rate(db_path, capsys)
    invoice = run_json(
        db_path,
        capsys,
        "invoice",
        "generate",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert isinstance(invoice, dict)
    voided = run_json(db_path, capsys, "invoice", "void", invoice["number"])
    assert isinstance(voided, dict)
    assert voided["status"] == "void"

    code, _, err = run(db_path, capsys, "invoice", "show", "INV-2026-9999")
    assert code == 3
    assert "not found" in err

    code, _, err = run(
        db_path,
        capsys,
        "rate",
        "add",
        "--name",
        "Bad",
        "--from",
        "2026-01-01",
        "--storage",
        "not-money",
    )
    assert code != 0
    assert "storage rate" in err

    # Audit trail recorded the billing actions with the default actor.
    conn = sqlite3.connect(db_path)
    actions = [row[0] for row in conn.execute("SELECT action FROM audit_log ORDER BY id")]
    conn.close()
    assert "rate_card.create" in actions
    assert "invoice.generate" in actions
    assert "invoice.void" in actions


def test_void_in_closed_month_asks_for_confirmation(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # Hand figures: 100 units all January at 0.10/unit-day is
    # 310.00 storage plus 50.00 receiving = 360.00, tax 36.00,
    # total 396.00. Issued 1 Feb; the desk day is 31 Dec 2026, so
    # a void dated 15 Nov 2026 lands in closed November 2026.
    add_rate(db_path, capsys)
    invoice = run_json(
        db_path,
        capsys,
        "invoice",
        "generate",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    assert isinstance(invoice, dict)
    assert invoice["total_cents"] == 39600
    run_json(db_path, capsys, "invoice", "issue", invoice["number"], "--at", "2026-02-01")

    code, _, err = run(db_path, capsys, "invoice", "void", invoice["number"], "--at", "2026-11-15")
    assert code != 0
    assert "November 2026 (2026-11)" in err
    assert "nothing was recorded" in err
    assert "--yes" in err

    unchanged = run_json(db_path, capsys, "invoice", "show", invoice["number"])
    assert isinstance(unchanged, dict)
    assert unchanged["status"] == "issued"
    assert unchanged["total_cents"] == 39600
    assert unchanged["paid_cents"] == 0
    assert not unchanged["voided_at"]
    conn = sqlite3.connect(db_path)
    void_audits = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE action = 'invoice.void'"
    ).fetchone()[0]
    conn.close()
    assert void_audits == 0

    voided = run_json(
        db_path, capsys, "invoice", "void", invoice["number"], "--at", "2026-11-15", "--yes"
    )
    assert isinstance(voided, dict)
    assert voided["status"] == "void"
    assert voided["voided_at"] == "2026-11-15T00:00:00Z"
    november = run_json(
        db_path,
        capsys,
        "invoice",
        "revenue",
        "--from-month",
        "2026-11",
        "--to-month",
        "2026-11",
    )
    assert isinstance(november, dict)
    assert november["total_cents"] == -36000
    assert november["tax_cents"] == -3600
