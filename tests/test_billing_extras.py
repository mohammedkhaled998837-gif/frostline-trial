"""Credit notes: issue, apply, refund, void, position, aging, migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import billing_extras, billing_extras_apply, billing_invoices, billing_reports
from frostline import db as db_module
from frostline.errors import NotFoundError, StateError, ValidationError
from helpers import seed_customer as _seed_customer

NOW = "2026-01-01T00:00:00Z"


def seed_customer(conn: sqlite3.Connection, code: str = "ACME", *, status: str = "active") -> int:
    return _seed_customer(conn, code, status=status, now=NOW)


def seed_invoice(
    conn: sqlite3.Connection,
    customer_id: int,
    number: str = "INV-2026-0001",
    *,
    status: str = "issued",
    total_cents: int = 11000,
    paid_cents: int = 0,
    issued_at: str = "2026-01-05T09:00:00Z",
    due_at: str = "2026-02-04",
    lines: list[tuple[str, int]] | None = None,
) -> int:
    """Invoice with storage/receiving lines summing under the total."""
    tax = total_cents - sum(amount for _desc, amount in (lines or [])) if lines else 1000
    cursor = conn.execute(
        "INSERT INTO invoices (customer_id, number, status, period_start, period_end, "
        "issued_at, due_at, subtotal_cents, tax_cents, total_cents, paid_cents, created_at) "
        "VALUES (?, ?, ?, '2026-01-01', '2026-01-31', ?, ?, ?, ?, ?, ?, ?)",
        (
            customer_id,
            number,
            status,
            issued_at if status != "draft" else "",
            due_at if status != "draft" else "",
            total_cents - tax,
            tax,
            total_cents,
            paid_cents,
            NOW,
        ),
    )
    invoice_id = int(cursor.lastrowid or 0)
    for description, amount in lines or [("Storage January", 6000), ("Receiving January", 4000)]:
        conn.execute(
            "INSERT INTO invoice_lines (invoice_id, kind, description, qty_units, "
            "unit_cents, amount_cents) VALUES (?, 'storage', ?, 0, 0, ?)",
            (invoice_id, description, amount),
        )
    conn.commit()
    return invoice_id


def line_ids(conn: sqlite3.Connection, invoice_id: int) -> list[int]:
    return [
        int(row["id"])
        for row in conn.execute(
            "SELECT id FROM invoice_lines WHERE invoice_id = ? ORDER BY id", (invoice_id,)
        )
    ]


# -- issuing ----------------------------------------------------------


def test_issue_flat_credit_note(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_invoice(conn, customer_id)
    note = billing_extras.issue_credit_note(
        conn,
        "inv-2026-0001",
        reason="Damaged cases credited",
        amount_cents=2500,
        issued_at="2026-01-10",
    )
    assert note["number"] == "CN-2026-0001"
    assert note["status"] == "open"
    assert note["customer_code"] == "ACME"
    assert note["invoice_number"] == "INV-2026-0001"
    assert note["amount_cents"] == 2500
    assert note["remaining_cents"] == 2500
    assert note["remaining_display"] == "USD 25.00"
    assert billing_extras.unapplied_credit_cents(conn, "ACME") == 2500


def test_issue_line_based_credit_note(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    invoice_id = seed_invoice(conn, customer_id)
    storage_line, receiving_line = line_ids(conn, invoice_id)
    note = billing_extras.issue_credit_note(
        conn,
        "INV-2026-0001",
        reason="Storage billed for the wrong chamber",
        lines=[(storage_line, 6000), (receiving_line, 1500)],
        issued_at="2026-01-10",
    )
    assert note["amount_cents"] == 7500
    assert [(line["invoice_line_id"], line["amount_cents"]) for line in note["lines"]] == [
        (storage_line, 6000),
        (receiving_line, 1500),
    ]
    # The storage line is now fully credited; one cent more is refused.
    with pytest.raises(ValidationError, match="uncredited remainder"):
        billing_extras.issue_credit_note(
            conn, "INV-2026-0001", reason="again", lines=[(storage_line, 1)]
        )


def test_issue_credit_guards(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_invoice(conn, customer_id)
    seed_invoice(conn, customer_id, "INV-2026-0002", status="draft")
    seed_invoice(conn, customer_id, "INV-2026-0003", status="void")
    with pytest.raises(StateError, match="draft"):
        billing_extras.issue_credit_note(conn, "INV-2026-0002", reason="too soon", amount_cents=100)
    with pytest.raises(StateError, match="void"):
        billing_extras.issue_credit_note(conn, "INV-2026-0003", reason="gone", amount_cents=100)
    with pytest.raises(ValidationError, match="exceeds"):
        billing_extras.issue_credit_note(
            conn, "INV-2026-0001", reason="too much", amount_cents=11001
        )
    with pytest.raises(ValidationError, match="give amount_cents or lines"):
        billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="neither")
    with pytest.raises(ValidationError, match="not both"):
        billing_extras.issue_credit_note(
            conn, "INV-2026-0001", reason="both", amount_cents=100, lines=[(1, 100)]
        )
    with pytest.raises(NotFoundError):
        billing_extras.issue_credit_note(conn, "INV-2026-9999", reason="ghost", amount_cents=100)


def test_credit_cannot_exceed_invoice_across_notes(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_invoice(conn, customer_id, total_cents=5000, lines=[("Storage", 5000)])
    billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="part", amount_cents=4000)
    with pytest.raises(ValidationError, match=r"uncredited remainder of USD 10\.00"):
        billing_extras.issue_credit_note(
            conn, "INV-2026-0001", reason="rest plus", amount_cents=1001
        )
    note = billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="rest", amount_cents=1000)
    assert note["number"] == "CN-2026-0002"


def test_voided_credit_frees_the_invoice_remainder(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_invoice(conn, customer_id, total_cents=5000, lines=[("Storage", 5000)])
    note = billing_extras.issue_credit_note(
        conn, "INV-2026-0001", reason="mistake", amount_cents=5000
    )
    billing_extras_apply.void_credit_note(conn, note["number"])
    replacement = billing_extras.issue_credit_note(
        conn, "INV-2026-0001", reason="correct one", amount_cents=5000
    )
    assert replacement["status"] == "open"


# -- applying ---------------------------------------------------------


def test_apply_credit_pays_invoice_and_moves_balance(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_invoice(conn, customer_id, "INV-2026-0001", status="paid", paid_cents=11000)
    seed_invoice(
        conn, customer_id, "INV-2026-0002", total_cents=8000, lines=[("Storage February", 8000)]
    )
    note = billing_extras.issue_credit_note(
        conn, "INV-2026-0001", reason="Overbilled January", amount_cents=3000
    )
    applied = billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0002")
    assert applied["applied_now_cents"] == 3000
    assert applied["status"] == "applied"
    assert applied["remaining_cents"] == 0
    assert applied["invoice_balance_cents"] == 5000
    invoice = billing_invoices.get_invoice(conn, "INV-2026-0002")
    assert invoice["paid_cents"] == 3000
    assert invoice["payments"][0]["method"] == "credit"
    assert invoice["payments"][0]["reference"] == note["number"]
    balance = billing_reports.customer_balance(conn, "ACME")
    assert balance["open_balance_cents"] == 5000


def test_apply_credit_partial_then_rest(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_invoice(conn, customer_id, "INV-2026-0001", status="paid", paid_cents=11000)
    seed_invoice(conn, customer_id, "INV-2026-0002", total_cents=2000, lines=[("Storage", 2000)])
    seed_invoice(conn, customer_id, "INV-2026-0003", total_cents=9000, lines=[("Storage", 9000)])
    note = billing_extras.issue_credit_note(
        conn, "INV-2026-0001", reason="goodwill", amount_cents=5000
    )
    # Default amount is capped by the target invoice balance.
    first = billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0002")
    assert first["applied_now_cents"] == 2000
    assert first["status"] == "partially_applied"
    assert first["invoice_status"] == "paid"
    second = billing_extras_apply.apply_credit(
        conn, note["number"], "INV-2026-0003", amount_cents=3000
    )
    assert second["status"] == "applied"
    assert second["invoice_balance_cents"] == 6000
    with pytest.raises(StateError, match="no credit remaining"):
        billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0003")


def test_apply_credit_guards(conn: sqlite3.Connection) -> None:
    acme = seed_customer(conn, "ACME")
    beta = seed_customer(conn, "BETA")
    seed_invoice(conn, acme, "INV-2026-0001", status="paid", paid_cents=11000)
    seed_invoice(conn, beta, "INV-2026-0002")
    seed_invoice(conn, acme, "INV-2026-0003", status="draft")
    seed_invoice(conn, acme, "INV-2026-0004", total_cents=9000, lines=[("Storage", 9000)])
    note = billing_extras.issue_credit_note(
        conn, "INV-2026-0001", reason="goodwill", amount_cents=2000
    )
    with pytest.raises(ValidationError, match="different customer"):
        billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0002")
    with pytest.raises(StateError, match="draft"):
        billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0003")
    with pytest.raises(ValidationError, match=r"exceeds the USD 20\.00 remaining"):
        billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0004", amount_cents=2001)
    seed_invoice(conn, acme, "INV-2026-0005", total_cents=1000, lines=[("Storage", 1000)])
    with pytest.raises(ValidationError, match=r"exceeds the balance of USD 10\.00"):
        billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0005", amount_cents=1500)


# -- refunding and voiding --------------------------------------------


def test_refund_credit_partial_and_full(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_invoice(conn, customer_id, status="paid", paid_cents=11000)
    note = billing_extras.issue_credit_note(
        conn, "INV-2026-0001", reason="returned goods", amount_cents=4000
    )
    first = billing_extras_apply.refund_credit(
        conn, note["number"], amount_cents=1500, reference="BNK-77"
    )
    assert first["status"] == "partially_applied"
    assert first["remaining_cents"] == 2500
    second = billing_extras_apply.refund_credit(conn, note["number"])
    assert second["refunded_now_cents"] == 2500
    assert second["status"] == "refunded"
    assert len(second["refunds"]) == 2
    assert billing_extras.unapplied_credit_cents(conn, "ACME") == 0
    with pytest.raises(StateError, match="no credit remaining"):
        billing_extras_apply.refund_credit(conn, note["number"])


def test_mixed_apply_and_refund_settles_as_applied(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_invoice(conn, customer_id, "INV-2026-0001", status="paid", paid_cents=11000)
    seed_invoice(conn, customer_id, "INV-2026-0002", total_cents=6000, lines=[("Storage", 6000)])
    note = billing_extras.issue_credit_note(
        conn, "INV-2026-0001", reason="split", amount_cents=5000
    )
    billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0002", amount_cents=2000)
    settled = billing_extras_apply.refund_credit(conn, note["number"])
    assert settled["status"] == "applied"
    assert settled["applied_cents"] == 2000
    assert settled["refunded_cents"] == 3000


def test_void_credit_note_rules(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_invoice(conn, customer_id, "INV-2026-0001", status="paid", paid_cents=11000)
    seed_invoice(conn, customer_id, "INV-2026-0002", total_cents=6000, lines=[("Storage", 6000)])
    untouched = billing_extras.issue_credit_note(
        conn, "INV-2026-0001", reason="typo", amount_cents=1000
    )
    voided = billing_extras_apply.void_credit_note(conn, untouched["number"])
    assert voided["status"] == "void"
    with pytest.raises(StateError, match="already void"):
        billing_extras_apply.void_credit_note(conn, untouched["number"])
    with pytest.raises(StateError, match="void"):
        billing_extras_apply.apply_credit(conn, untouched["number"], "INV-2026-0002")

    used = billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="real", amount_cents=1000)
    billing_extras_apply.apply_credit(conn, used["number"], "INV-2026-0002", amount_cents=1)
    with pytest.raises(StateError, match="cannot be voided"):
        billing_extras_apply.void_credit_note(conn, used["number"])


# -- position and aging ------------------------------------------------


def test_customer_position_nets_unapplied_credit(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_invoice(conn, customer_id, "INV-2026-0001", status="paid", paid_cents=11000)
    seed_invoice(conn, customer_id, "INV-2026-0002", total_cents=8000, lines=[("Storage", 8000)])
    billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="goodwill", amount_cents=3000)
    position = billing_extras_apply.customer_position(conn, "ACME")
    assert position["open_balance_cents"] == 8000
    assert position["unapplied_credit_cents"] == 3000
    assert position["net_owed_cents"] == 5000
    assert position["net_owed_display"] == "USD 50.00"


def test_aging_with_credit_nets_and_lists_credit_only_customers(
    conn: sqlite3.Connection,
) -> None:
    acme = seed_customer(conn, "ACME")
    beta = seed_customer(conn, "BETA")
    # ACME: overdue invoice plus unapplied credit against a paid one.
    seed_invoice(
        conn,
        acme,
        "INV-2026-0001",
        status="overdue",
        due_at="2026-01-10",
        total_cents=8000,
        lines=[("Storage", 8000)],
    )
    seed_invoice(conn, acme, "INV-2026-0002", status="paid", paid_cents=11000)
    billing_extras.issue_credit_note(conn, "INV-2026-0002", reason="goodwill", amount_cents=3000)
    # BETA: credit only, nothing owed.
    seed_invoice(conn, beta, "INV-2026-0003", status="paid", paid_cents=11000)
    billing_extras.issue_credit_note(conn, "INV-2026-0003", reason="goodwill", amount_cents=1200)
    report = billing_extras_apply.aging_with_credit(conn, as_of="2026-02-01")
    by_code = {entry["customer_code"]: entry for entry in report["customers"]}
    assert by_code["ACME"]["days_1_30"] == 8000
    assert by_code["ACME"]["unapplied_credit_cents"] == 3000
    assert by_code["ACME"]["net_total_cents"] == 5000
    assert by_code["BETA"]["total_cents"] == 0
    assert by_code["BETA"]["net_total_cents"] == -1200
    assert report["totals"]["unapplied_credit_cents"] == 4200
    assert report["totals"]["net_total_cents"] == 8000 - 4200


def test_list_credit_notes_filters(conn: sqlite3.Connection) -> None:
    acme = seed_customer(conn, "ACME")
    beta = seed_customer(conn, "BETA")
    seed_invoice(conn, acme, "INV-2026-0001", status="paid", paid_cents=11000)
    seed_invoice(conn, beta, "INV-2026-0002", status="paid", paid_cents=11000)
    billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="a", amount_cents=100)
    second = billing_extras.issue_credit_note(conn, "INV-2026-0002", reason="b", amount_cents=200)
    billing_extras_apply.void_credit_note(conn, second["number"])
    assert [n["customer_code"] for n in billing_extras.list_credit_notes(conn)] == [
        "BETA",
        "ACME",
    ]
    assert len(billing_extras.list_credit_notes(conn, customer_code="acme")) == 1
    assert len(billing_extras.list_credit_notes(conn, status="void")) == 1
    with pytest.raises(ValidationError):
        billing_extras.list_credit_notes(conn, status="pending")


# -- migration ----------------------------------------------------------


def test_v1_database_migrates_to_v2(tmp_path: Path) -> None:
    """A database created at schema v1 gains the billing tables and
    keeps its data when opened by current code."""
    path = tmp_path / "warehouse.db"
    raw = sqlite3.connect(path)
    raw.executescript(db_module._MIGRATION_1)
    raw.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    raw.execute("INSERT INTO schema_migrations VALUES (1, ?)", (NOW,))
    raw.execute("INSERT INTO customers (code, name, created_at) VALUES ('ACME', 'Acme', ?)", (NOW,))
    raw.commit()
    raw.close()

    conn = db_module.connect(path)
    try:
        assert db_module.schema_version(conn) == db_module.SCHEMA_VERSION
        assert db_module.SCHEMA_VERSION >= 2
        tables = {
            str(row["name"])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {
            "credit_notes",
            "credit_note_lines",
            "credit_applications",
            "credit_refunds",
            "dunning_notices",
        } <= tables
        customer = conn.execute("SELECT code FROM customers").fetchone()
        assert customer["code"] == "ACME"
        # The migrated database is fully usable for credit notes.
        customer_id = int(
            conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()["id"]
        )
        seed_invoice(conn, customer_id, status="paid", paid_cents=11000)
        note = billing_extras.issue_credit_note(
            conn, "INV-2026-0001", reason="post-migration", amount_cents=500
        )
        assert note["number"].startswith("CN-")
    finally:
        conn.close()
    # Reopening does not re-run migrations or fail.
    conn = db_module.connect(path)
    try:
        assert db_module.schema_version(conn) == db_module.SCHEMA_VERSION
    finally:
        conn.close()
