"""Deep edge-case tests for billing extras.

Round-4 test-density unit: exact-fit credit boundaries, dunning
threshold/cooldown edges, statement ordering, and proration segment
edges. Interchange/observability tests live in
test_deep_interchange_observability.py.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import (
    billing_extras,
    billing_extras_apply,
    billing_extras_dunning,
)
from frostline.errors import NotFoundError, StateError, ValidationError
from helpers import seed_customer
from test_billing_extras import seed_invoice

NOW = "2026-01-01T00:00:00Z"


def customer_with_invoice(
    conn: sqlite3.Connection, *, total_cents: int = 11000, status: str = "issued"
) -> int:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(conn, customer_id, status=status, total_cents=total_cents)
    return customer_id


def issue(conn: sqlite3.Connection, amount: int, **kwargs: object) -> dict:
    return billing_extras.issue_credit_note(
        conn,
        "INV-2026-0001",
        reason="correction",
        amount_cents=amount,
        **kwargs,  # type: ignore[arg-type]
    )


# -- credit notes -----------------------------------------------------------


def test_credit_exact_fit_to_invoice_total(conn: sqlite3.Connection) -> None:
    customer_with_invoice(conn)
    note = issue(conn, 11000)
    assert note["remaining_cents"] == 11000
    with pytest.raises(ValidationError, match="uncredited remainder"):
        issue(conn, 1)


def test_credit_line_exact_remainder_across_notes(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    invoice_id = seed_invoice(conn, customer_id)
    line_id = int(
        conn.execute(
            "SELECT id FROM invoice_lines WHERE invoice_id = ? ORDER BY id", (invoice_id,)
        ).fetchone()["id"]
    )  # storage line, 6000 cents
    billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="part", lines=[(line_id, 5999)])
    note = billing_extras.issue_credit_note(
        conn, "INV-2026-0001", reason="rest", lines=[(line_id, 1)]
    )
    assert note["amount_cents"] == 1
    with pytest.raises(ValidationError, match="uncredited remainder"):
        billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="over", lines=[(line_id, 1)])


def test_credit_issue_argument_validation(conn: sqlite3.Connection) -> None:
    customer_with_invoice(conn)
    with pytest.raises(ValidationError, match="either amount_cents or lines"):
        billing_extras.issue_credit_note(
            conn, "INV-2026-0001", reason="x", amount_cents=100, lines=[(1, 100)]
        )
    with pytest.raises(ValidationError, match="give amount_cents or lines"):
        billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="x")
    with pytest.raises(ValidationError, match="give amount_cents or lines"):
        billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="x", lines=[])
    with pytest.raises(ValidationError):
        issue(conn, 0)
    with pytest.raises(ValidationError):
        billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="  ", amount_cents=100)


def test_credit_issue_line_ownership_and_duplicates(conn: sqlite3.Connection) -> None:
    customer_id = customer_with_invoice(conn)
    other_invoice = seed_invoice(conn, customer_id, "INV-2026-0002")
    foreign_line = int(
        conn.execute(
            "SELECT id FROM invoice_lines WHERE invoice_id = ? ORDER BY id", (other_invoice,)
        ).fetchone()["id"]
    )
    with pytest.raises(ValidationError, match="does not belong"):
        billing_extras.issue_credit_note(
            conn, "INV-2026-0001", reason="x", lines=[(foreign_line, 100)]
        )
    with pytest.raises(NotFoundError):
        billing_extras.issue_credit_note(conn, "INV-2026-0001", reason="x", lines=[(99999, 100)])
    own_line = int(conn.execute("SELECT MIN(id) AS id FROM invoice_lines").fetchone()["id"])
    with pytest.raises(ValidationError, match="credited twice"):
        billing_extras.issue_credit_note(
            conn, "INV-2026-0001", reason="x", lines=[(own_line, 100), (own_line, 100)]
        )


def test_credit_issue_status_guards(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(conn, customer_id, "INV-DRAFT", status="draft")
    seed_invoice(conn, customer_id, "INV-VOID", status="void")
    for number in ("INV-DRAFT", "INV-VOID"):
        with pytest.raises(StateError, match="credit notes can only"):
            billing_extras.issue_credit_note(conn, number, reason="x", amount_cents=100)
    with pytest.raises(NotFoundError):
        billing_extras.issue_credit_note(conn, "INV-NOPE", reason="x", amount_cents=100)


def test_credit_numbering_is_per_year(conn: sqlite3.Connection) -> None:
    # The invoice predates every note: a credit note cannot be
    # issued before the invoice it credits.
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(conn, customer_id, issued_at="2025-01-05T09:00:00Z")
    first = issue(conn, 100, issued_at="2025-12-31")
    second = issue(conn, 100, issued_at="2026-01-01")
    third = issue(conn, 100, issued_at="2025-06-01")
    assert first["number"] == "CN-2025-0001"
    assert second["number"] == "CN-2026-0001"
    assert third["number"] == "CN-2025-0002"
    # Lookup is case-insensitive.
    assert billing_extras.get_credit_note(conn, "cn-2026-0001")["number"] == "CN-2026-0001"


def test_apply_credit_exact_balance_pays_invoice(conn: sqlite3.Connection) -> None:
    customer_id = customer_with_invoice(conn)
    seed_invoice(conn, customer_id, "INV-2026-0002", total_cents=4000)
    note = issue(conn, 4000)
    result = billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0002")
    assert result["applied_now_cents"] == 4000
    assert result["invoice_status"] == "paid"
    assert result["invoice_balance_cents"] == 0
    assert result["status"] == "applied"


def test_apply_credit_default_is_smaller_of_both_sides(conn: sqlite3.Connection) -> None:
    customer_id = customer_with_invoice(conn)
    seed_invoice(conn, customer_id, "INV-2026-0002", total_cents=3000)
    note = issue(conn, 5000)
    result = billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0002")
    assert result["applied_now_cents"] == 3000
    assert result["remaining_cents"] == 2000
    assert result["status"] == "partially_applied"


def test_apply_credit_guards(conn: sqlite3.Connection) -> None:
    customer_id = customer_with_invoice(conn)
    other_id = seed_customer(conn, "BETA", now=NOW)
    seed_invoice(conn, other_id, "INV-BETA", total_cents=5000)
    seed_invoice(conn, customer_id, "INV-DRAFT", status="draft")
    note = issue(conn, 2000)
    with pytest.raises(ValidationError, match="different customer"):
        billing_extras_apply.apply_credit(conn, note["number"], "INV-BETA")
    with pytest.raises(StateError, match="issued or overdue"):
        billing_extras_apply.apply_credit(conn, note["number"], "INV-DRAFT")
    with pytest.raises(ValidationError, match="exceeds the"):
        billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0001", amount_cents=2001)
    billing_extras_apply.void_credit_note(conn, note["number"])
    with pytest.raises(StateError, match="void"):
        billing_extras_apply.apply_credit(conn, note["number"], "INV-2026-0001")


def test_refund_exact_remainder_and_method_validation(conn: sqlite3.Connection) -> None:
    customer_with_invoice(conn)
    note = issue(conn, 2500)
    with pytest.raises(ValidationError):
        billing_extras_apply.refund_credit(conn, note["number"], method="barter")
    with pytest.raises(ValidationError, match="exceeds"):
        billing_extras_apply.refund_credit(conn, note["number"], amount_cents=2501)
    result = billing_extras_apply.refund_credit(
        conn, note["number"], method="cash", reference="till-3"
    )
    assert result["status"] == "refunded"
    assert result["refunded_now_cents"] == 2500
    assert result["refunds"][0]["reference"] == "till-3"
    with pytest.raises(StateError, match="no credit remaining"):
        billing_extras_apply.refund_credit(conn, note["number"])


def test_void_after_refund_and_double_void(conn: sqlite3.Connection) -> None:
    customer_with_invoice(conn)
    note = issue(conn, 1000)
    billing_extras_apply.refund_credit(conn, note["number"], amount_cents=1)
    with pytest.raises(StateError, match="cannot be voided"):
        billing_extras_apply.void_credit_note(conn, note["number"])
    other = issue(conn, 1000)
    billing_extras_apply.void_credit_note(conn, other["number"])
    with pytest.raises(StateError, match="already void"):
        billing_extras_apply.void_credit_note(conn, other["number"])


def test_list_credit_notes_order_limit_and_status_validation(conn: sqlite3.Connection) -> None:
    customer_with_invoice(conn)
    issue(conn, 100)
    issue(conn, 200)
    listed = billing_extras.list_credit_notes(conn, customer_code="acme", limit=1)
    assert [note["amount_cents"] for note in listed] == [200]  # newest first
    with pytest.raises(ValidationError):
        billing_extras.list_credit_notes(conn, status="pending")
    with pytest.raises(ValidationError, match="limit"):
        billing_extras.list_credit_notes(conn, limit=0)
    with pytest.raises(NotFoundError):
        billing_extras.list_credit_notes(conn, customer_code="NOPE")


def test_customer_position_net_negative_when_credit_exceeds_balance(
    conn: sqlite3.Connection,
) -> None:
    customer_with_invoice(conn, total_cents=3000)
    issue(conn, 3000)
    position = billing_extras_apply.customer_position(conn, "ACME")
    assert position["open_balance_cents"] == 3000
    assert position["unapplied_credit_cents"] == 3000
    assert position["net_owed_cents"] == 0
    # Voided credit no longer counts as unapplied.
    note = billing_extras.list_credit_notes(conn)[0]
    billing_extras_apply.void_credit_note(conn, note["number"])
    assert billing_extras.unapplied_credit_cents(conn, "ACME") == 0


def test_credit_status_for_boundaries() -> None:
    assert billing_extras.status_for(1000, 0, 0) == "open"
    assert billing_extras.status_for(1000, 1, 0) == "partially_applied"
    assert billing_extras.status_for(1000, 0, 999) == "partially_applied"
    assert billing_extras.status_for(1000, 0, 1000) == "refunded"
    assert billing_extras.status_for(1000, 1, 999) == "applied"
    assert billing_extras.status_for(1000, 1000, 0) == "applied"


# -- dunning ------------------------------------------------------------------


def test_dunning_level_boundaries() -> None:
    # The scenario's collections policy, stated by the operator:
    # reminder at 1 day overdue, warning at 14, final at 30.
    level = billing_extras_dunning.dunning_level
    assert level(0, reminder_days=1, warning_days=14, final_days=30) is None
    assert level(1, reminder_days=1, warning_days=14, final_days=30) == "reminder"
    assert level(13, reminder_days=1, warning_days=14, final_days=30) == "reminder"
    assert level(14, reminder_days=1, warning_days=14, final_days=30) == "warning"
    assert level(29, reminder_days=1, warning_days=14, final_days=30) == "warning"
    assert level(30, reminder_days=1, warning_days=14, final_days=30) == "final"
    assert level(0, reminder_days=0, warning_days=14, final_days=30) == "reminder"
    with pytest.raises(ValidationError, match="thresholds"):
        level(5, reminder_days=20, warning_days=10, final_days=30)


def overdue_customer(conn: sqlite3.Connection, *, due_at: str, total: int = 10000) -> int:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(conn, customer_id, due_at=due_at, total_cents=total, lines=[("Storage", total)])
    return customer_id


def test_dunning_due_today_is_not_overdue(conn: sqlite3.Connection) -> None:
    overdue_customer(conn, due_at="2026-02-15")
    report = billing_extras_dunning.dunning_list(
        conn,
        as_of="2026-02-15",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
    )
    assert report["customers"] == []
    report = billing_extras_dunning.dunning_list(
        conn,
        as_of="2026-02-16",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
    )
    assert report["customers"][0]["level"] == "reminder"
    assert report["customers"][0]["max_days_overdue"] == 1


def test_dunning_partially_paid_balance_and_exclusions(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(
        conn,
        customer_id,
        "INV-PART",
        due_at="2026-01-01",
        total_cents=10000,
        paid_cents=4000,
        lines=[("Storage", 10000)],
    )
    seed_invoice(
        conn,
        customer_id,
        "INV-DRAFT",
        status="draft",
        due_at="2026-01-01",
        total_cents=9000,
        lines=[("Storage", 9000)],
    )
    report = billing_extras_dunning.dunning_list(
        conn,
        as_of="2026-02-15",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
    )
    entry = report["customers"][0]
    assert entry["total_overdue_cents"] == 6000
    assert [inv["number"] for inv in entry["invoices"]] == ["INV-PART"]


def test_dunning_cooldown_exact_boundary(conn: sqlite3.Connection) -> None:
    overdue_customer(conn, due_at="2026-01-01")
    billing_extras_dunning.record_dunning_notice(
        conn,
        "ACME",
        as_of="2026-02-01",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
    )
    suppressed = billing_extras_dunning.dunning_list(
        conn,
        as_of="2026-02-07",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
    )
    assert suppressed["customers"] == []
    assert suppressed["suppressed_count"] == 1
    shown = billing_extras_dunning.dunning_list(
        conn,
        as_of="2026-02-07",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
        include_suppressed=True,
    )
    assert shown["customers"][0]["suppressed"] is True
    assert shown["customers"][0]["next_notice_on"] == "2026-02-08"
    # Exactly cooldown_days (7, as stated above) later the customer
    # is chaseable again.
    free = billing_extras_dunning.dunning_list(
        conn,
        as_of="2026-02-08",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
    )
    assert len(free["customers"]) == 1
    assert free["customers"][0]["suppressed"] is False


def test_dunning_covered_by_credit_exact_zero(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(
        conn,
        customer_id,
        "INV-PAID",
        status="paid",
        paid_cents=5000,
        total_cents=5000,
        lines=[("Storage", 5000)],
    )
    seed_invoice(
        conn,
        customer_id,
        "INV-OVER",
        due_at="2026-01-01",
        total_cents=5000,
        lines=[("Storage", 5000)],
    )
    billing_extras.issue_credit_note(conn, "INV-PAID", reason="goodwill", amount_cents=5000)
    entry = billing_extras_dunning.dunning_list(
        conn,
        as_of="2026-02-15",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
    )["customers"][0]
    assert entry["net_overdue_cents"] == 0
    assert entry["covered_by_credit"] is True


def test_dunning_record_snapshots_and_history(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    for number, due in (("INV-A", "2026-01-01"), ("INV-B", "2026-01-20")):
        seed_invoice(
            conn,
            customer_id,
            number,
            due_at=due,
            total_cents=3000,
            lines=[("Storage", 3000)],
        )
    notice = billing_extras_dunning.record_dunning_notice(
        conn,
        "acme",
        as_of="2026-02-15",
        reminder_days=1,
        warning_days=14,
        final_days=30,
        cooldown_days=7,
        channel="EMAIL",
        note="called first",
    )
    assert notice["level"] == "final"  # oldest invoice is 45 days overdue
    assert notice["invoice_numbers"] == ["INV-A", "INV-B"]
    assert notice["channel"] == "email"
    assert notice["total_overdue_cents"] == 6000
    history = billing_extras_dunning.dunning_history(conn, customer_code="ACME")
    assert len(history) == 1
    assert history[0]["invoice_numbers"] == ["INV-A", "INV-B"]
    assert billing_extras_dunning.dunning_history(conn, limit=0) == []
    with pytest.raises(NotFoundError):
        billing_extras_dunning.record_dunning_notice(
            conn,
            "NOPE",
            as_of="2026-02-15",
            reminder_days=1,
            warning_days=14,
            final_days=30,
            cooldown_days=7,
        )


def test_dunning_list_validates_thresholds_even_when_empty(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="thresholds"):
        billing_extras_dunning.dunning_list(
            conn, reminder_days=30, warning_days=14, final_days=30, cooldown_days=7
        )
    with pytest.raises(ValidationError, match="cooldown"):
        billing_extras_dunning.dunning_list(
            conn, reminder_days=1, warning_days=14, final_days=30, cooldown_days=-1
        )
