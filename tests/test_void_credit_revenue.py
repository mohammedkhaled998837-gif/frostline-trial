"""Void and credit-note reversals land in the month they happen.

Hand numbers, worked before any code ran:

- 160.00 issued 1 Dec 2025 (tax 16.00, total 176.00, qty 16),
  voided and reissued 6 Jan 2026, plus a second January invoice of
  310.00 (tax 31.00, total 341.00, qty 31).
  Revenue: Dec 160.00, Jan 310.00 - 160.00 + 160.00 = 310.00,
  total 470.00. Tax: Dec 16.00, Jan 31.00, total 47.00.
  Quantity: Dec 16, Jan 31 - 16 + 16 = 31.
- A 41.00 credit note on 3 Feb 2026: February revenue -41.00, the
  running total falls from 470.00 to 429.00. Credit notes carry no
  net/tax split, so the full 41.00 reverses revenue and tax stays.
- Voiding that note on 10 Mar 2026: March +41.00, total back to
  470.00, and February still shows -41.00 when rerun.
"""

from __future__ import annotations

import sqlite3

from billing_helpers import seed_customer
from frostline import (
    billing_extras,
    billing_extras_apply,
    billing_extras_statements,
    billing_invoices,
    billing_reports,
)

NOW = "2025-12-01T00:00:00Z"


def seed_issued(  # noqa: PLR0917 - hand-number table rows read as one line each
    conn: sqlite3.Connection,
    customer_id: int,
    number: str,
    issued_day: str,
    subtotal_cents: int,
    tax_cents: int,
    qty_units: int,
) -> None:
    cursor = conn.execute(
        "INSERT INTO invoices (customer_id, number, status, issued_at, due_at, "
        "subtotal_cents, tax_cents, total_cents, paid_cents, created_at) "
        "VALUES (?, ?, 'issued', ?, '2026-02-01', ?, ?, ?, 0, ?)",
        (
            customer_id,
            number,
            f"{issued_day}T09:00:00Z",
            subtotal_cents,
            tax_cents,
            subtotal_cents + tax_cents,
            NOW,
        ),
    )
    conn.execute(
        "INSERT INTO invoice_lines (invoice_id, kind, description, qty_units, "
        "unit_cents, amount_cents) VALUES (?, 'storage', 'Storage', ?, 1000, ?)",
        (int(cursor.lastrowid or 0), qty_units, subtotal_cents),
    )
    conn.commit()


def month_rows(summary: dict) -> list[tuple[str, str, int, int]]:
    return [
        (row["month"], row["kind"], row["amount_cents"], row["qty_units"])
        for row in summary["rows"]
    ]


def december_january(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    seed_issued(conn, customer_id, "INV-2025-0001", "2025-12-01", 16000, 1600, 16)
    billing_invoices.void_invoice(conn, "INV-2025-0001", voided_at="2026-01-06", confirm=True)
    seed_issued(conn, customer_id, "INV-2026-0001", "2026-01-06", 16000, 1600, 16)
    seed_issued(conn, customer_id, "INV-2026-0002", "2026-01-20", 31000, 3100, 31)


def test_void_reverses_in_void_month_and_statement_shows_two_lines(
    conn: sqlite3.Connection,
) -> None:
    december_january(conn)
    voided = billing_invoices.get_invoice(conn, "INV-2025-0001")
    assert voided["status"] == "void"
    assert voided["voided_at"].startswith("2026-01-06")

    december = billing_reports.revenue_summary(conn, from_month="2025-12", to_month="2025-12")
    assert month_rows(december) == [("2025-12", "storage", 16000, 16)]
    assert december["total_cents"] == 16000
    assert december["tax_cents"] == 1600

    january = billing_reports.revenue_summary(conn, from_month="2026-01", to_month="2026-01")
    # 310.00 second invoice - 160.00 void + 160.00 reissue = 310.00.
    assert month_rows(january) == [("2026-01", "storage", 31000, 31)]
    assert january["total_cents"] == 31000
    assert january["tax_cents"] == 3100

    combined = billing_reports.revenue_summary(conn, from_month="2025-12", to_month="2026-01")
    assert combined["total_cents"] == 47000
    assert combined["tax_cents"] == 4700

    spanning = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2025-12-01", period_end="2026-01-31"
    )
    assert [
        (entry["date"], entry["kind"], entry["reference"], entry["amount_cents"])
        for entry in spanning["entries"]
    ] == [
        ("2025-12-01", "invoice", "INV-2025-0001", 17600),
        ("2026-01-06", "invoice", "INV-2026-0001", 17600),
        ("2026-01-06", "invoice_void", "INV-2025-0001", -17600),
        ("2026-01-20", "invoice", "INV-2026-0002", 34100),
    ]
    assert spanning["closing_balance_cents"] == 51700

    december_statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2025-12-01", period_end="2025-12-31"
    )
    assert december_statement["invoiced_cents"] == 17600
    assert december_statement["closing_balance_cents"] == 17600

    january_statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert january_statement["opening_balance_cents"] == 17600
    assert january_statement["closing_balance_cents"] == 51700


def test_credit_note_reverses_revenue_and_its_void_reverses_back(
    conn: sqlite3.Connection,
) -> None:
    december_january(conn)
    note = billing_extras.issue_credit_note(
        conn,
        "INV-2026-0002",
        reason="February discount",
        amount_cents=4100,
        issued_at="2026-02-03",
    )
    february = billing_reports.revenue_summary(conn, from_month="2026-02", to_month="2026-02")
    assert month_rows(february) == [("2026-02", "credit_note", -4100, 0)]
    assert february["total_cents"] == -4100
    # No net/tax split is stored on a credit note: the full amount
    # reverses revenue, tax is not adjusted, and the report says so.
    assert february["tax_cents"] == 0
    assert "no net/tax split" in february["credit_note_tax_note"]

    through_february = billing_reports.revenue_summary(
        conn, from_month="2025-12", to_month="2026-02"
    )
    assert through_february["total_cents"] == 42900
    assert through_february["tax_cents"] == 4700
    assert through_february["by_kind"]["credit_note"] == -4100

    february_statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-02-01", period_end="2026-02-28"
    )
    assert february_statement["unapplied_credit_cents"] == 4100
    assert february_statement["net_owed_cents"] == 51700 - 4100

    billing_extras_apply.void_credit_note(conn, note["number"], voided_at="2026-03-10")
    march = billing_reports.revenue_summary(conn, from_month="2026-03", to_month="2026-03")
    assert month_rows(march) == [("2026-03", "credit_note", 4100, 0)]
    assert march["total_cents"] == 4100

    # February rerun after the March void keeps its closed number.
    february_rerun = billing_reports.revenue_summary(conn, from_month="2026-02", to_month="2026-02")
    assert february_rerun["total_cents"] == -4100
    through_march = billing_reports.revenue_summary(conn, from_month="2025-12", to_month="2026-03")
    assert through_march["total_cents"] == 47000
    assert through_march["tax_cents"] == 4700

    february_statement_rerun = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-02-01", period_end="2026-02-28"
    )
    assert february_statement_rerun["unapplied_credit_cents"] == 4100
    march_statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2026-03-01", period_end="2026-03-31"
    )
    assert [
        (entry["date"], entry["kind"], entry["amount_cents"])
        for entry in march_statement["entries"]
    ] == [("2026-03-10", "credit_note_void", 4100)]
    assert march_statement["unapplied_credit_cents"] == 0
    assert march_statement["net_owed_cents"] == 51700


def test_year_end_voids_do_not_rewrite_december(conn: sqlite3.Connection) -> None:
    # Hand numbers: 200.00 issued 15 Dec 2025, 50.00 credit note
    # 20 Dec 2025, note voided 5 Jan 2026, invoice voided 6 Jan 2026.
    # December revenue 200.00 - 50.00 = 150.00 before and after the
    # January voids; January +50.00 - 200.00 = -150.00; total zero.
    customer_id = seed_customer(conn)
    seed_issued(conn, customer_id, "INV-2025-0100", "2025-12-15", 20000, 0, 20)
    note = billing_extras.issue_credit_note(
        conn,
        "INV-2025-0100",
        reason="December discount",
        amount_cents=5000,
        issued_at="2025-12-20",
    )
    december_before = billing_reports.revenue_summary(
        conn, from_month="2025-12", to_month="2025-12"
    )
    assert december_before["total_cents"] == 15000

    billing_extras_apply.void_credit_note(conn, note["number"], voided_at="2026-01-05")
    billing_invoices.void_invoice(conn, "INV-2025-0100", voided_at="2026-01-06", confirm=True)

    december_after = billing_reports.revenue_summary(conn, from_month="2025-12", to_month="2025-12")
    assert month_rows(december_after) == month_rows(december_before)
    assert december_after["total_cents"] == 15000
    january = billing_reports.revenue_summary(conn, from_month="2026-01", to_month="2026-01")
    assert january["total_cents"] == -15000
    assert billing_reports.revenue_summary(conn)["total_cents"] == 0


def test_old_voids_take_their_date_from_the_audit_log(conn: sqlite3.Connection) -> None:
    # Rows voided before voided_at existed: the audit void line is
    # the only date, and it dates the reversal.
    customer_id = seed_customer(conn)
    seed_issued(conn, customer_id, "INV-2025-0200", "2025-11-10", 7000, 700, 7)
    conn.execute("UPDATE invoices SET status = 'void' WHERE number = 'INV-2025-0200'")
    conn.execute(
        "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('sam', 'invoice.void', 'invoice', 'INV-2025-0200', '{}', "
        "'2025-12-03T09:00:00Z')"
    )
    conn.commit()
    november = billing_reports.revenue_summary(conn, from_month="2025-11", to_month="2025-11")
    assert november["total_cents"] == 7000
    assert november["tax_cents"] == 700
    december = billing_reports.revenue_summary(conn, from_month="2025-12", to_month="2025-12")
    assert december["total_cents"] == -7000
    assert december["tax_cents"] == -700
    statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start="2025-12-01", period_end="2025-12-31"
    )
    assert statement["opening_balance_cents"] == 7700
    assert [
        (entry["date"], entry["kind"], entry["amount_cents"]) for entry in statement["entries"]
    ] == [("2025-12-03", "invoice_void", -7700)]
    assert statement["closing_balance_cents"] == 0


def test_undated_voids_stay_out_of_unbounded_revenue(conn: sqlite3.Connection) -> None:
    # Hand numbers: a 160.00 invoice (tax 16.00, qty 16) issued
    # 1 Dec 2025 and a 41.00 credit note issued 3 Feb 2026, both
    # void with no voided_at and no audit void line. Neither void
    # can be placed in a month, so both documents stay out entirely:
    # unbounded and bounded revenue are zero with no rows, never a
    # month-None reversal of -160.00 / -16 qty / -16.00 tax.
    customer_id = seed_customer(conn)
    seed_issued(conn, customer_id, "INV-2025-0300", "2025-12-01", 16000, 1600, 16)
    invoice_id = conn.execute("SELECT id FROM invoices WHERE number = 'INV-2025-0300'").fetchone()[
        "id"
    ]
    conn.execute("UPDATE invoices SET status = 'void' WHERE number = 'INV-2025-0300'")
    conn.execute(
        "INSERT INTO credit_notes (customer_id, invoice_id, number, status, "
        "amount_cents, reason, issued_at, created_at) VALUES "
        "(?, ?, 'CN-2026-0300', 'void', 4100, 'Undated void', "
        "'2026-02-03T09:00:00Z', '2026-02-03T09:00:00Z')",
        (customer_id, invoice_id),
    )
    conn.commit()
    unbounded = billing_reports.revenue_summary(conn)
    assert unbounded["rows"] == []
    assert unbounded["total_cents"] == 0
    assert unbounded["tax_cents"] == 0
    bounded = billing_reports.revenue_summary(conn, from_month="2025-12", to_month="2026-03")
    assert bounded["rows"] == []
    assert bounded["total_cents"] == 0
    assert bounded["tax_cents"] == 0
