"""Round-4 adversarial review: billing races.

Uses the shared harness in ``review_round4_helpers``: two writers
rendezvous at transaction entry, exactly one may win, and the loser
must get a typed Frostline error with stored state intact.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from frostline import billing, billing_extras_runs, billing_invoices
from frostline import db as db_module
from frostline.errors import ConflictError, FrostlineError, StateError, ValidationError
from helpers import seed_customer, seed_lot, seed_product
from review_round4_helpers import assert_one_winner, query, race, sync_at_transaction

# -- billing ------------------------------------------------------------------
#
# January activity: 10 units received Jan 1 and stored all month.
# Storage 10 * 31 days * 10c = 3100, receiving 10 * 50c = 500,
# subtotal 3600, tax 10% = 360, total 3960.


def billing_db(tmp_path: Path) -> Path:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    customer = seed_customer(conn, now="2026-01-01T00:00:00Z")
    product = seed_product(conn, customer, now="2026-01-01T00:00:00Z")
    lot = seed_lot(conn, product, now="2026-01-01T00:00:00Z")
    conn.execute(
        "INSERT INTO movements (lot_id, kind, qty_units, created_at) "
        "VALUES (?, 'receive', 10, '2026-01-01T00:00:00Z')",
        (lot,),
    )
    conn.commit()
    billing.create_rate_card(
        conn,
        name="Standard 2026",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        tax_rate_bps=1000,
    )
    conn.close()
    return path


def issued_invoice_db(tmp_path: Path) -> tuple[Path, str]:
    path = billing_db(tmp_path)
    conn = db_module.connect(path)
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    assert invoice["total_cents"] == 3960
    billing_invoices.issue_invoice(conn, str(invoice["number"]))
    conn.close()
    return path, str(invoice["number"])


def test_concurrent_generate_never_double_bills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = billing_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: billing_invoices.generate_invoice(
                conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
            ),
            lambda conn: billing_invoices.generate_invoice(
                conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
            ),
        ],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM invoices WHERE status != 'void'") == [(1,)]


def test_concurrent_prorated_and_plain_generate_never_double_bill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = billing_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: billing_invoices.generate_invoice(
                conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
            ),
            lambda conn: billing_extras_runs.generate_invoice_prorated(
                conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
            ),
        ],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM invoices WHERE status != 'void'") == [(1,)]


def test_concurrent_billing_runs_invoice_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = billing_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: billing_extras_runs.billing_run(
                conn, period_start="2026-01-01", period_end="2026-01-31"
            ),
            lambda conn: billing_extras_runs.billing_run(
                conn, period_start="2026-01-01", period_end="2026-01-31"
            ),
        ],
    )
    for item in outcomes:
        assert not isinstance(item, BaseException), outcomes
    assert query(path, "SELECT COUNT(*) FROM invoices WHERE status != 'void'") == [(1,)]
    generated = sum(int(item["counts"].get("generated", 0)) for item in outcomes)
    skipped = sum(int(item["counts"].get("skipped_overlap", 0)) for item in outcomes)
    assert (generated, skipped) == (1, 1), outcomes


def test_concurrent_full_payments_collect_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, number = issued_invoice_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: billing_invoices.record_payment(conn, number, amount_cents=3960),
            lambda conn: billing_invoices.record_payment(conn, number, amount_cents=3960),
        ],
    )
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], FrostlineError), outcomes
    assert not isinstance(errors[0], sqlite3.Error), outcomes
    assert query(path, "SELECT status, paid_cents FROM invoices") == [("paid", 3960)]
    assert query(path, "SELECT COALESCE(SUM(amount_cents), 0) FROM payments") == [(3960,)]


def test_concurrent_partial_payments_never_overpay_or_lose_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, number = issued_invoice_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: billing_invoices.record_payment(conn, number, amount_cents=2000),
            lambda conn: billing_invoices.record_payment(conn, number, amount_cents=2000),
        ],
    )
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], ValidationError), outcomes
    # Ledger and paid_cents agree exactly; neither double-collected
    # nor lost.
    assert query(path, "SELECT status, paid_cents FROM invoices") == [("issued", 2000)]
    assert query(path, "SELECT COALESCE(SUM(amount_cents), 0) FROM payments") == [(2000,)]


def test_void_racing_payment_never_resurrects_or_swallows_money(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, number = issued_invoice_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: billing_invoices.void_invoice(conn, number),
            lambda conn: billing_invoices.record_payment(conn, number, amount_cents=1000),
        ],
    )
    assert_one_winner(outcomes, StateError)
    status, paid = query(path, "SELECT status, paid_cents FROM invoices")[0]
    collected = query(path, "SELECT COALESCE(SUM(amount_cents), 0) FROM payments")[0][0]
    if status == "void":
        assert (paid, collected) == (0, 0)
    else:
        assert status == "issued"
        assert (paid, collected) == (1000, 1000)


def test_issue_racing_void_one_winner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = billing_db(tmp_path)
    conn = db_module.connect(path)
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    number = str(invoice["number"])
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: billing_invoices.issue_invoice(conn, number),
            lambda conn: billing_invoices.void_invoice(conn, number),
        ],
    )
    # Issue-then-void is a legitimate sequence (an unpaid issued
    # invoice may be voided), so both may succeed in that order;
    # void-then-issue must refuse. Either way the invoice ends void
    # and is never resurrected back to issued.
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) <= 1, outcomes
    for error in errors:
        assert isinstance(error, StateError), outcomes
    assert query(path, "SELECT status FROM invoices") == [("void",)]


def test_concurrent_issue_one_winner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = billing_db(tmp_path)
    conn = db_module.connect(path)
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    number = str(invoice["number"])
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: billing_invoices.issue_invoice(conn, number),
            lambda conn: billing_invoices.issue_invoice(conn, number),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert query(path, "SELECT status FROM invoices") == [("issued",)]
    assert query(path, "SELECT COUNT(*) FROM audit_log WHERE action = 'invoice.issue'") == [(1,)]


def test_concurrent_negative_adjustments_never_below_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = billing_db(tmp_path)
    conn = db_module.connect(path)
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )
    number = str(invoice["number"])
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: billing_invoices.add_adjustment(
                conn, number, amount_cents=-3000, description="credit A"
            ),
            lambda conn: billing_invoices.add_adjustment(
                conn, number, amount_cents=-3000, description="credit B"
            ),
        ],
    )
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], ValidationError), outcomes
    assert query(path, "SELECT subtotal_cents, total_cents FROM invoices") == [(600, 660)]


def test_concurrent_deactivate_rate_card_one_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = billing_db(tmp_path)
    card_id = int(query(path, "SELECT id FROM rate_cards")[0][0])
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: billing.deactivate_rate_card(conn, card_id),
            lambda conn: billing.deactivate_rate_card(conn, card_id),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert query(path, "SELECT active FROM rate_cards") == [(0,)]


def test_billing_run_issue_refusal_does_not_abort_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A concurrent void between generate and issue must not kill the
    # run after earlier invoices committed: the draft is reported.
    path = billing_db(tmp_path)
    conn = db_module.connect(path)

    def refuse_issue(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise StateError("invoice is void; only a draft can be issued")

    monkeypatch.setattr(billing_invoices, "issue_invoice", refuse_issue)
    result = billing_extras_runs.billing_run(
        conn, period_start="2026-01-01", period_end="2026-01-31", issue=True
    )
    conn.close()
    assert result["counts"] == {"generated": 1}
    assert result["outcomes"][0]["invoice_status"] == "draft"
    assert "issue refused" in result["outcomes"][0]["detail"]
    assert query(path, "SELECT COUNT(*) FROM audit_log WHERE action = 'billing.run'") == [(1,)]
