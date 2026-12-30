"""Statements, dunning, price-change proration, and the billing run."""

from __future__ import annotations

import inspect
import sqlite3
from pathlib import Path

import pytest

from frostline import (
    billing,
    billing_extras,
    billing_extras_apply,
    billing_extras_dunning,
    billing_extras_runs,
    billing_extras_statements,
    billing_invoices,
)
from frostline.cli import main
from frostline.errors import ConflictError, StateError, ValidationError
from helpers import seed_customer as _seed_customer
from test_billing_extras import seed_invoice

NOW = "2026-01-01T00:00:00Z"


def seed_customer(conn: sqlite3.Connection, code: str = "ACME", *, status: str = "active") -> int:
    return _seed_customer(conn, code, status=status, now=NOW)


def seed_lot(conn: sqlite3.Connection, customer_id: int, sku: str = "PEAS") -> int:
    cursor = conn.execute(
        "INSERT INTO products (customer_id, sku, name, created_at) VALUES (?, ?, ?, ?)",
        (customer_id, sku, sku.title(), NOW),
    )
    product_id = int(cursor.lastrowid or 0)
    cursor = conn.execute(
        "INSERT INTO lots (product_id, lot_code, created_at) VALUES (?, 'L1', ?)",
        (product_id, NOW),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_movement(conn: sqlite3.Connection, lot_id: int, kind: str, qty: int, day: str) -> None:
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) VALUES (?, ?, ?, ?)",
        (kind, lot_id, qty, f"{day}T08:00:00Z"),
    )
    conn.commit()


def seed_payment(
    conn: sqlite3.Connection, invoice_id: int, amount: int, day: str, method: str = "bank"
) -> None:
    conn.execute(
        "INSERT INTO payments (invoice_id, amount_cents, method, received_at, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (invoice_id, amount, method, f"{day}T10:00:00Z", NOW),
    )
    conn.execute(
        "UPDATE invoices SET paid_cents = paid_cents + ? WHERE id = ?", (amount, invoice_id)
    )
    conn.commit()


# -- statements ---------------------------------------------------------


def build_statement_scenario(conn: sqlite3.Connection) -> None:
    """December invoice part-paid; January invoice, credit, payments."""
    customer_id = seed_customer(conn)
    december = seed_invoice(
        conn,
        customer_id,
        "INV-2025-0001",
        total_cents=10000,
        issued_at="2025-12-05T09:00:00Z",
        due_at="2026-01-04",
        lines=[("Storage December", 10000)],
    )
    seed_payment(conn, december, 4000, "2025-12-20")
    seed_invoice(
        conn,
        customer_id,
        "INV-2026-0001",
        total_cents=8000,
        issued_at="2026-01-05T09:00:00Z",
        due_at="2026-02-04",
        lines=[("Storage January", 8000)],
    )
    note = billing_extras.issue_credit_note(
        conn,
        "INV-2025-0001",
        reason="December overbilling",
        amount_cents=2000,
        issued_at="2026-01-10",
    )
    billing_extras_apply.apply_credit(
        conn, note["number"], "INV-2026-0001", amount_cents=1500, applied_at="2026-01-12"
    )
    billing_invoices.record_payment(
        conn, "INV-2026-0001", amount_cents=3000, received_at="2026-01-15"
    )
    billing_extras_apply.refund_credit(conn, note["number"], refunded_at="2026-01-20")


def test_statement_running_balance(conn: sqlite3.Connection) -> None:
    build_statement_scenario(conn)
    statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert statement["opening_balance_cents"] == 6000
    assert [(e["date"], e["kind"], e["running_balance_cents"]) for e in statement["entries"]] == [
        ("2026-01-05", "invoice", 14000),
        ("2026-01-10", "credit_note", 14000),
        ("2026-01-12", "credit_application", 12500),
        ("2026-01-15", "payment", 9500),
        ("2026-01-20", "credit_refund", 9500),
    ]
    assert statement["invoiced_cents"] == 8000
    assert statement["paid_cents"] == 4500
    assert statement["closing_balance_cents"] == 9500
    assert statement["unapplied_credit_cents"] == 0
    assert statement["net_owed_cents"] == 9500


def test_statement_shows_unapplied_credit_and_net(conn: sqlite3.Connection) -> None:
    build_statement_scenario(conn)
    # Mid-January, before the credit was applied or refunded.
    statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-01-01", period_end="2026-01-11"
    )
    assert statement["closing_balance_cents"] == 14000
    assert statement["unapplied_credit_cents"] == 2000
    assert statement["net_owed_cents"] == 12000
    text = billing_extras_statements.render_statement_text(statement)
    assert "Statement for" in text
    assert "Opening balance" in text
    assert "Less unapplied credit" in text
    assert "Net amount owed" in text
    assert "120.00" in text


def test_statement_empty_period_and_bad_period(conn: sqlite3.Connection) -> None:
    seed_customer(conn)
    statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-03-01", period_end="2026-03-31"
    )
    assert statement["entries"] == []
    assert statement["closing_balance_cents"] == 0
    with pytest.raises(ValidationError, match="before period start"):
        billing_extras_statements.customer_statement(
            conn, "ACME", period_start="2026-03-31", period_end="2026-03-01"
        )


# -- dunning ------------------------------------------------------------


def build_dunning_scenario(conn: sqlite3.Connection) -> None:
    acme = seed_customer(conn, "ACME")
    beta = seed_customer(conn, "BETA")
    gamma = seed_customer(conn, "GAMMA")
    seed_invoice(
        conn,
        acme,
        "INV-2026-0001",
        status="overdue",
        due_at="2026-01-10",
        total_cents=8000,
        lines=[("Storage", 8000)],
    )
    seed_invoice(
        conn,
        beta,
        "INV-2026-0002",
        status="issued",
        due_at="2026-01-25",
        total_cents=5000,
        lines=[("Storage", 5000)],
    )
    seed_invoice(
        conn,
        gamma,
        "INV-2026-0003",
        status="issued",
        due_at="2026-02-14",
        total_cents=3000,
        lines=[("Storage", 3000)],
    )
    seed_invoice(
        conn,
        gamma,
        "INV-2026-0004",
        status="issued",
        due_at="2026-02-20",
        total_cents=9000,
        lines=[("Storage", 9000)],
    )


def test_dunning_levels(conn: sqlite3.Connection) -> None:
    # The scenario's collections policy, stated by the operator:
    # reminder at 1 day overdue, warning at 14, final at 30.
    level = billing_extras_dunning.dunning_level
    assert level(0, reminder_days=1, warning_days=14, final_days=30) is None
    assert level(1, reminder_days=1, warning_days=14, final_days=30) == "reminder"
    assert level(13, reminder_days=1, warning_days=14, final_days=30) == "reminder"
    assert level(14, reminder_days=1, warning_days=14, final_days=30) == "warning"
    assert level(30, reminder_days=1, warning_days=14, final_days=30) == "final"
    with pytest.raises(ValidationError, match="thresholds"):
        level(5, reminder_days=10, warning_days=5, final_days=30)


def test_dunning_policy_must_be_stated_explicitly(tmp_path: Path) -> None:
    # No silent collections policy: every policy parameter is a
    # required argument, and every policy flag is required on the CLI.
    thresholds = ("reminder_days", "warning_days", "final_days")
    for func, names in (
        (billing_extras_dunning.dunning_level, thresholds),
        (billing_extras_dunning.dunning_list, (*thresholds, "cooldown_days")),
        (billing_extras_dunning.record_dunning_notice, (*thresholds, "cooldown_days")),
    ):
        parameters = inspect.signature(func).parameters
        for name in names:
            assert parameters[name].default is inspect.Parameter.empty, (func, name)

    flags = [
        "--reminder-days",
        "1",
        "--warning-days",
        "14",
        "--final-days",
        "30",
        "--cooldown",
        "7",
    ]
    db = str(tmp_path / "cli.db")
    for leaf in (["dunning", "list"], ["dunning", "record", "ACME"]):
        for omitted in range(0, len(flags), 2):
            argv = ["--db", db, *leaf, *flags[:omitted], *flags[omitted + 2 :]]
            with pytest.raises(SystemExit) as excinfo:
                main(argv)
            assert excinfo.value.code == 2, argv


def test_dunning_list_levels_and_order(conn: sqlite3.Connection) -> None:
    build_dunning_scenario(conn)
    report = billing_extras_dunning.dunning_list(
        conn,
        as_of="2026-02-15",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
    )
    assert [
        (e["customer_code"], e["level"], e["max_days_overdue"]) for e in report["customers"]
    ] == [
        ("ACME", "final", 36),
        ("BETA", "warning", 21),
        ("GAMMA", "reminder", 1),
    ]
    gamma = report["customers"][2]
    # Only the past-due invoice is chased, not the one due Feb 20.
    assert [i["number"] for i in gamma["invoices"]] == ["INV-2026-0003"]
    assert report["total_overdue_cents"] == 8000 + 5000 + 3000
    assert report["suppressed_count"] == 0


def test_dunning_cooldown_suppresses_and_force_overrides(conn: sqlite3.Connection) -> None:
    build_dunning_scenario(conn)
    notice = billing_extras_dunning.record_dunning_notice(
        conn,
        "ACME",
        as_of="2026-02-15",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
        actor="sam",
    )
    assert notice["level"] == "final"
    assert notice["invoice_numbers"] == ["INV-2026-0001"]
    assert notice["total_overdue_cents"] == 8000

    report = billing_extras_dunning.dunning_list(
        conn,
        as_of="2026-02-18",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
    )
    assert [e["customer_code"] for e in report["customers"]] == ["BETA", "GAMMA"]
    assert report["suppressed_count"] == 1
    with_suppressed = billing_extras_dunning.dunning_list(
        conn,
        as_of="2026-02-18",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
        include_suppressed=True,
    )
    acme = next(e for e in with_suppressed["customers"] if e["customer_code"] == "ACME")
    assert acme["suppressed"] is True
    assert acme["next_notice_on"] == "2026-02-22"

    with pytest.raises(StateError, match="cooldown"):
        billing_extras_dunning.record_dunning_notice(
            conn,
            "ACME",
            as_of="2026-02-18",
            reminder_days=1,
            warning_days=14,
            final_days=30,
            cooldown_days=7,
        )
    forced = billing_extras_dunning.record_dunning_notice(
        conn,
        "ACME",
        as_of="2026-02-18",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
        force=True,
        note="Promised date missed",
    )
    assert forced["level"] == "final"
    history = billing_extras_dunning.dunning_history(conn, customer_code="ACME")
    assert len(history) == 2
    assert history[0]["note"] == "Promised date missed"


def test_dunning_nothing_overdue_and_covered_by_credit(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    with pytest.raises(StateError, match="nothing to chase"):
        billing_extras_dunning.record_dunning_notice(
            conn,
            "ACME",
            as_of="2026-02-15",
            reminder_days=1,
            warning_days=14,
            final_days=30,
            cooldown_days=7,
        )
    seed_invoice(conn, customer_id, "INV-2026-0001", status="paid", paid_cents=11000)
    seed_invoice(
        conn,
        customer_id,
        "INV-2026-0002",
        status="overdue",
        due_at="2026-01-10",
        total_cents=4000,
        lines=[("Storage", 4000)],
    )
    billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="goodwill", amount_cents=5000)
    report = billing_extras_dunning.dunning_list(
        conn,
        as_of="2026-02-15",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
    )
    entry = report["customers"][0]
    assert entry["covered_by_credit"] is True
    assert entry["net_overdue_cents"] == -1000


# -- proration ----------------------------------------------------------


def build_proration_scenario(conn: sqlite3.Connection, *, new_tax_bps: int = 1000) -> None:
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 100, "2026-01-01")
    seed_movement(conn, lot_id, "pick", -10, "2026-01-20")
    conn.execute(
        "INSERT INTO orders (customer_id, reference, status, shipped_at, created_at) "
        "VALUES (?, 'ORD-1', 'shipped', '2026-01-20T10:00:00Z', ?)",
        (customer_id, NOW),
    )
    conn.commit()
    billing.create_rate_card(
        conn,
        name="Old rates",
        customer_code="ACME",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        tax_rate_bps=1000,
    )
    billing.create_rate_card(
        conn,
        name="New rates",
        customer_code="ACME",
        effective_from="2026-01-16",
        storage_cents_per_unit_day=20,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=40,
        shipping_cents_per_order=500,
        tax_rate_bps=new_tax_bps,
    )


def test_prorated_preview_splits_at_price_change(conn: sqlite3.Connection) -> None:
    build_proration_scenario(conn)
    preview = billing_extras_runs.preview_charges_prorated(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert preview["prorated"] is True
    assert [
        (s["period_start"], s["period_end"], s["rate_card_name"]) for s in preview["segments"]
    ] == [
        ("2026-01-01", "2026-01-15", "Old rates"),
        ("2026-01-16", "2026-01-31", "New rates"),
    ]
    # Segment 1: 1500 unit-days at 10c + receiving 100 at 50c = 20000.
    # Segment 2: 1480 unit-days at 20c + picking 10 at 40c + shipping = 30500.
    assert [s["subtotal_cents"] for s in preview["segments"]] == [20000, 30500]
    assert preview["subtotal_cents"] == 50500
    assert preview["tax_cents"] == 5050
    assert preview["total_cents"] == 55550
    assert preview["tax_rate_bps"] == 1000
    storage_lines = [line for line in preview["lines"] if line["kind"] == "storage"]
    assert [line["amount_cents"] for line in storage_lines] == [15000, 29600]


def test_prorated_tax_change_and_generate(conn: sqlite3.Connection) -> None:
    build_proration_scenario(conn, new_tax_bps=2000)
    preview = billing_extras_runs.preview_charges_prorated(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    # Segment taxes: 20000 at 10% + 30500 at 20% = 2000 + 6100.
    assert preview["tax_cents"] == 8100
    assert preview["tax_rate_bps"] is None
    invoice = billing_extras_runs.generate_invoice_prorated(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert invoice["status"] == "draft"
    assert invoice["total_cents"] == 50500 + 8100
    assert invoice["prorated"] is True
    assert len(invoice["segments"]) == 2
    with pytest.raises(ConflictError, match="already covers"):
        billing_extras_runs.generate_invoice_prorated(
            conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
        )


def test_prorated_without_change_matches_plain_preview(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 50, "2026-01-01")
    billing.create_rate_card(
        conn,
        name="Only rates",
        customer_code="ACME",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        tax_rate_bps=1000,
    )
    prorated = billing_extras_runs.preview_charges_prorated(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    plain = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert prorated["prorated"] is False
    assert prorated["total_cents"] == plain["total_cents"]
    assert prorated["subtotal_cents"] == plain["subtotal_cents"]


def test_prorated_minimum_charge_applies_once_at_final_card(
    conn: sqlite3.Connection,
) -> None:
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 10, "2026-01-01")
    billing.create_rate_card(
        conn,
        name="Old",
        customer_code="ACME",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=1,
        min_charge_cents=100,
    )
    billing.create_rate_card(
        conn,
        name="New",
        customer_code="ACME",
        effective_from="2026-01-16",
        storage_cents_per_unit_day=1,
        min_charge_cents=5000,
    )
    preview = billing_extras_runs.preview_charges_prorated(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    # Storage alone is 310 unit-days at 1c; the final card's minimum floors it.
    assert preview["subtotal_cents"] == 5000
    minimum_lines = [line for line in preview["lines"] if line["kind"] == "minimum"]
    assert len(minimum_lines) == 1
    assert minimum_lines[0]["amount_cents"] == 5000 - 310


# -- recurring billing run ----------------------------------------------


def build_run_scenario(conn: sqlite3.Connection) -> None:
    acme = seed_customer(conn, "ACME")
    seed_customer(conn, "BETA")  # active, no activity, no card of its own
    gamma = seed_customer(conn, "GAMMA", status="suspended")
    lot_id = seed_lot(conn, acme)
    seed_movement(conn, lot_id, "receive", 100, "2026-01-01")
    gamma_lot = seed_lot(conn, gamma, sku="CORN")
    seed_movement(conn, gamma_lot, "receive", 50, "2026-01-01")
    billing.create_rate_card(
        conn,
        name="Acme rates",
        customer_code="ACME",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        tax_rate_bps=1000,
    )


def test_billing_run_dry_then_real_then_overlap(conn: sqlite3.Connection) -> None:
    build_run_scenario(conn)
    dry = billing_extras_runs.billing_run(
        conn, period_start="2026-01-01", period_end="2026-01-31", dry_run=True
    )
    outcomes = {o["customer_code"]: o["outcome"] for o in dry["outcomes"]}
    assert outcomes == {
        "ACME": "would_generate",
        "BETA": "error",  # no rate card covers BETA
        "GAMMA": "skipped_inactive",
    }
    assert billing_invoices.list_invoices(conn) == []

    real = billing_extras_runs.billing_run(
        conn, period_start="2026-01-01", period_end="2026-01-31", issue=True
    )
    outcomes = {o["customer_code"]: o["outcome"] for o in real["outcomes"]}
    assert outcomes["ACME"] == "generated"
    acme = next(o for o in real["outcomes"] if o["customer_code"] == "ACME")
    assert acme["invoice_status"] == "issued"
    # Storage 3100 unit-days at 10c + receiving 100 at 50c, plus 10% tax.
    assert acme["total_cents"] == 36000 + 3600
    assert real["generated_total_cents"] == acme["total_cents"]

    rerun = billing_extras_runs.billing_run(
        conn, period_start="2026-01-01", period_end="2026-01-31"
    )
    outcomes = {o["customer_code"]: o["outcome"] for o in rerun["outcomes"]}
    assert outcomes["ACME"] == "skipped_overlap"
    assert len(billing_invoices.list_invoices(conn)) == 1


def test_billing_run_no_activity_and_prorated(conn: sqlite3.Connection) -> None:
    build_proration_scenario(conn)
    seed_customer(conn, "IDLE")
    billing.create_rate_card(
        conn,
        name="Idle rates",
        customer_code="IDLE",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
    )
    result = billing_extras_runs.billing_run(
        conn, period_start="2026-01-01", period_end="2026-01-31", prorated=True
    )
    outcomes = {o["customer_code"]: o for o in result["outcomes"]}
    assert outcomes["ACME"]["outcome"] == "generated"
    assert outcomes["ACME"]["total_cents"] == 55550
    assert outcomes["IDLE"]["outcome"] == "skipped_no_activity"
    with pytest.raises(ValidationError, match="before period start"):
        billing_extras_runs.billing_run(conn, period_start="2026-02-01", period_end="2026-01-01")
