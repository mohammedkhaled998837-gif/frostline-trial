"""Payments and backup from the operator screen.

Direct handler calls against a real database, the way the screen
routes will call them. The January invoice is the known 322.30 one
from the billing screen tests, so paid and remaining amounts below
are exact. Backup tests use a real file database and prove the
trial restore lands in a throwaway copy, never the live warehouse.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from billing_helpers import seed_january_activity
from frostline import db as db_module
from frostline import webui_billing, webui_payments
from frostline.errors import FrostlineError, ValidationError

CARD_FORM = {
    "name": "Standard 2026",
    "customer_code": "",
    "effective_from": "2026-01-01",
    "effective_to": "",
    "storage": "0.10",
    "receiving": "0.50",
    "picking": "0.30",
    "shipping": "5.00",
    "min_charge": "0",
    "tax_percent": "10",
}
PERIOD_FORM = {
    "customer_code": "ACME",
    "period_start": "2026-01-01",
    "period_end": "2026-01-31",
    "rate_card_id": "",
}


def issued_invoice(conn: sqlite3.Connection) -> str:
    seed_january_activity(conn)
    webui_billing.handle_rate_card(conn, dict(CARD_FORM), "sam")
    draft = webui_billing.handle_generate(conn, dict(PERIOD_FORM), "sam")
    issued = webui_billing.handle_issue(conn, {"number": str(draft["number"])}, "sam")
    assert issued["total_cents"] == 32230
    return str(issued["number"])


def test_page_shows_open_invoice_paid_and_remaining(conn: sqlite3.Connection) -> None:
    number = issued_invoice(conn)
    body = webui_payments.payments_page(conn)
    assert number in body
    assert "322.30" in body
    assert "Record payment" in body
    assert "Create backup" in body


def test_partial_then_full_payment_from_screen(conn: sqlite3.Connection) -> None:
    number = issued_invoice(conn)
    body = webui_payments.handle_payment(
        conn,
        {
            "number": number,
            "amount": "100.00",
            "received_on": "2026-02-03",
            "method": "bank",
            "reference": "FT-991",
        },
        "sam",
    )
    assert "100.00" in body
    assert "paid 100.00" in body
    assert "remaining 222.30" in body
    row = conn.execute(
        "SELECT amount_cents, method, reference, received_at FROM payments"
    ).fetchone()
    assert tuple(row) == (10000, "bank", "FT-991", "2026-02-03T00:00:00Z")

    body = webui_payments.handle_payment(
        conn,
        {
            "number": number,
            "amount": "222.30",
            "received_on": "",
            "method": "card",
            "reference": "",
        },
        "sam",
    )
    assert "remaining 0.00" in body
    assert "paid" in body
    invoice = conn.execute("SELECT status, paid_cents FROM invoices").fetchone()
    assert tuple(invoice) == ("paid", 32230)


def test_overpayment_refused_plainly_and_saves_nothing(conn: sqlite3.Connection) -> None:
    number = issued_invoice(conn)
    with pytest.raises(FrostlineError, match=r"exceeds the balance of USD 322\.30"):
        webui_payments.handle_payment(
            conn,
            {
                "number": number,
                "amount": "322.31",
                "received_on": "",
                "method": "bank",
                "reference": "",
            },
            "sam",
        )
    assert conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 0
    assert conn.execute("SELECT paid_cents FROM invoices").fetchone()[0] == 0


def test_payment_mistakes_are_plain(conn: sqlite3.Connection) -> None:
    number = issued_invoice(conn)
    base = {"number": number, "amount": "10", "received_on": "", "method": "bank", "reference": ""}
    with pytest.raises(ValidationError, match="choose the invoice"):
        webui_payments.handle_payment(conn, dict(base, number=""), "sam")
    with pytest.raises(ValidationError, match="amount is blank"):
        webui_payments.handle_payment(conn, dict(base, amount=""), "sam")
    with pytest.raises(ValidationError, match="more than zero"):
        webui_payments.handle_payment(conn, dict(base, amount="0"), "sam")
    with pytest.raises(FrostlineError, match="payment method"):
        webui_payments.handle_payment(conn, dict(base, method="barter"), "sam")
    with pytest.raises(FrostlineError, match="received"):
        webui_payments.handle_payment(conn, dict(base, received_on="03/02/2026"), "sam")
    assert conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 0


def test_backup_button_and_trial_restore(tmp_path: Path) -> None:
    live = tmp_path / "warehouse.db"
    conn = db_module.connect(live)
    try:
        number = issued_invoice(conn)
        backups = tmp_path / "backups"
        body = webui_payments.handle_backup(
            conn, {"backup_directory": str(backups), "label": "month end"}, "sam"
        )
        assert "Backup created" in body
        files = sorted(backups.glob("*.db"))
        assert len(files) == 1
        assert "month-end" in files[0].name
        assert files[0].name in body
        assert "Trial restore" in body

        live_before = live.read_bytes()
        body = webui_payments.handle_trial_restore(conn, {"backup_path": str(files[0])}, "sam")
        assert "Trial restore passed" in body
        assert "counts match" in body
        assert number in body or "invoices 1" in body
        # The live warehouse was not replaced or rewritten by the trial.
        assert live.read_bytes() == live_before
        assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 1
    finally:
        conn.close()


def test_trial_restore_refuses_junk_and_missing(tmp_path: Path) -> None:
    conn = db_module.connect(tmp_path / "warehouse.db")
    try:
        junk = tmp_path / "junk.db"
        junk.write_text("not a database", encoding="utf-8")
        with pytest.raises(FrostlineError, match="trial restore"):
            webui_payments.handle_trial_restore(conn, {"backup_path": str(junk)}, "sam")
        with pytest.raises(ValidationError, match="choose a backup"):
            webui_payments.handle_trial_restore(conn, {"backup_path": ""}, "sam")
    finally:
        conn.close()


def test_reloading_payments_keeps_chosen_backup_folder(tmp_path: Path) -> None:
    """Walk-18 friction: reloading Payments reset the folder to
    "backups", so trial restore proved an older backup there."""
    conn = db_module.connect(tmp_path / "warehouse.db")
    try:
        # Before any backup, the plain default folder is shown.
        assert "No backups found in folder backups yet" in (
            webui_payments.payments_page(conn)
        ) or "Showing backups in folder backups" in webui_payments.payments_page(conn)

        chosen = tmp_path / "today-backups"
        body = webui_payments.handle_backup(
            conn, {"backup_directory": str(chosen), "label": "today"}, "sam"
        )
        files = sorted(chosen.glob("*.db"))
        assert len(files) == 1
        assert f"{files[0].name} (newest)" in body

        # A plain reload (no folder named) lists the chosen folder
        # again, with today's backup marked newest on its row.
        reloaded = webui_payments.payments_page(conn)
        assert f"Showing backups in folder {chosen}" in reloaded
        assert f"{files[0].name} (newest)" in reloaded
        assert f"value='{chosen}'" in reloaded

        # The trial result names the exact file and folder proved.
        proved = webui_payments.handle_trial_restore(conn, {"backup_path": str(files[0])}, "sam")
        assert f"Trial restore passed for {files[0].name} in {chosen}" in proved
    finally:
        conn.close()
