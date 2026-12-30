"""Deep boundary tests: shortfall settlement, aging, unpriced.

Split from test_deep_ops4_commercial at the shortfall seam
(600-line cap).
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest

from frostline import billing_invoices, contracts, shortfall_billing
from frostline.contracts_schema import apply_contracts_schema
from frostline.errors import ConflictError, ValidationError
from frostline.shortfall_billing_schema import apply_shortfall_billing_schema
from helpers import seed_customer
from test_contracts import make_card, seed_activity
from test_shortfall_billing import JANUARY, january_contract, seeded_january

# -- shortfall: settlement, aging, unpriced --------------------------


@pytest.fixture(autouse=True)
def _shortfall_schema(conn: sqlite3.Connection) -> None:
    apply_contracts_schema(conn)
    apply_shortfall_billing_schema(conn)


def test_settlement_boundary_window_end_must_fully_elapse(
    conn: sqlite3.Connection,
) -> None:
    seeded_january(conn)
    # On Jan 31 the covered window has not fully elapsed yet.
    on_end = shortfall_billing.unbilled_shortfall(conn, customer_code="ACME", as_of="2026-01-31")
    assert on_end["contract_month_count"] == 0
    day_after = shortfall_billing.unbilled_shortfall(conn, customer_code="ACME", as_of="2026-02-01")
    assert day_after["contract_month_count"] == 1
    assert day_after["contract_months"][0]["age_days"] == 1
    assert day_after["buckets"] == {"0-7": 1, "8-30": 0, "31-90": 0, "90+": 0}


@pytest.mark.parametrize(
    ("age_days", "bucket"),
    [(7, "0-7"), (8, "8-30"), (30, "8-30"), (31, "31-90"), (90, "31-90"), (91, "90+")],
)
def test_unbilled_aging_bucket_boundaries(
    conn: sqlite3.Connection, age_days: int, bucket: str
) -> None:
    seeded_january(conn)
    as_of = date(2026, 1, 31) + timedelta(days=age_days)
    report = shortfall_billing.unbilled_shortfall(
        conn, customer_code="ACME", as_of=as_of.isoformat()
    )
    assert report["contract_months"][0]["age_days"] == age_days
    assert report["buckets"][bucket] == 1
    assert report["bucket_cents"][bucket] == 3360
    assert sum(report["buckets"].values()) == 1
    assert sum(report["bucket_cents"].values()) == report["total_cents"] == 3360


@pytest.mark.parametrize(
    ("period_start", "period_end", "included"),
    [
        ("2026-01-31", "2026-01-31", True),  # window end exactly inside
        ("2026-01-01", "2026-01-30", False),  # period ends a day early
        ("2026-02-01", "2026-02-28", False),  # period starts a day late
        ("2025-12-01", "2026-01-31", True),
    ],
)
def test_preview_period_membership_by_window_end(
    conn: sqlite3.Connection, period_start: str, period_end: str, included: bool
) -> None:
    seeded_january(conn)
    preview = shortfall_billing.preview_shortfall_billing(
        conn, customer_code="ACME", period_start=period_start, period_end=period_end
    )
    assert preview["contract_month_count"] == (1 if included else 0)
    assert preview["total_cents"] == (3360 if included else 0)


def test_unpriced_becomes_priced_when_rate_card_arrives(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    contract = contracts.create_contract(
        conn,
        customer_code="ACME",
        valid_from="2026-01-01",
        valid_to="2026-01-31",
        committed_units_per_month=100,
        shortfall_fee_bps=5000,
    )
    contracts.activate_contract(conn, contract["number"])
    before = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    assert before["unpriced_count"] == 1
    assert before["total_cents"] == 0
    make_card(conn)
    after = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    # No tier reached pricing: card storage 10c, 840 * 10 * 0.5.
    assert after["unpriced_count"] == 0
    assert after["contract_month_count"] == 1
    assert after["total_cents"] == 4200
    unbilled = shortfall_billing.unbilled_shortfall(conn, customer_code="ACME", as_of="2026-02-15")
    assert unbilled["unpriced_count"] == 0
    assert unbilled["total_cents"] == 4200


def test_unpriced_only_when_shortfall_and_fee_both_positive(
    conn: sqlite3.Connection,
) -> None:
    seed_activity(conn)
    # Fulfilled commitment, no rate anywhere: zero, not unpriced.
    fulfilled = contracts.create_contract(
        conn,
        customer_code="ACME",
        valid_from="2026-01-01",
        valid_to="2026-01-31",
        committed_units_per_month=10,
        shortfall_fee_bps=5000,
    )
    contracts.activate_contract(conn, fulfilled["number"])
    preview = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    assert preview["zero_fee_count"] == 1
    assert preview["unpriced_count"] == 0
    contracts.terminate_contract(conn, fulfilled["number"], reason="done")
    # Shortfall exists but the fee rate is zero: still zero, not unpriced.
    free = contracts.create_contract(
        conn,
        customer_code="ACME",
        valid_from="2026-01-01",
        valid_to="2026-01-31",
        committed_units_per_month=100,
        shortfall_fee_bps=0,
    )
    contracts.activate_contract(conn, free["number"])
    preview = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    assert preview["zero_fee_count"] == 1
    assert preview["unpriced_count"] == 0
    assert preview["total_cents"] == 0


def test_partial_month_prorates_commitment(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = contracts.create_contract(
        conn,
        customer_code="ACME",
        valid_from="2026-01-16",
        valid_to="2026-01-31",
        committed_units_per_month=100,
        shortfall_fee_bps=5000,
    )
    contracts.activate_contract(conn, contract["number"])
    preview = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    entry = preview["contract_months"][0]
    assert entry["window_start"] == "2026-01-16"
    assert entry["window_end"] == "2026-01-31"
    assert entry["committed_unit_days"] == 100 * 16
    assert entry["actual_unit_days"] == 60 * 16  # 60 units remain after Jan 11
    assert entry["shortfall_unit_days"] == 640
    assert entry["fee_cents"] == 640 * 10 // 2


@pytest.mark.parametrize(
    ("year", "days"),
    [(2026, 28), (2028, 29)],
)
def test_february_commitment_leap_year(conn: sqlite3.Connection, year: int, days: int) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = contracts.create_contract(
        conn,
        customer_code="ACME",
        valid_from=f"{year}-02-01",
        valid_to=f"{year}-02-{days}",
        committed_units_per_month=100,
        shortfall_fee_bps=5000,
    )
    contracts.activate_contract(conn, contract["number"])
    report = shortfall_billing.unbilled_shortfall(conn, customer_code="ACME", as_of=f"{year}-03-01")
    january = [m for m in report["contract_months"] if m["month"] == f"{year}-02"]
    assert len(january) == 1
    assert january[0]["committed_unit_days"] == 100 * days
    assert january[0]["window_end"] == f"{year}-02-{days}"


@pytest.mark.parametrize(
    ("fee_bps", "expected_fee"),
    [(1500, 2), (1499, 1), (500, 1), (499, 0)],
)
def test_fee_half_up_tie(conn: sqlite3.Connection, fee_bps: int, expected_fee: int) -> None:
    # One covered day (Jan 31), 61 committed vs 60 stored: shortfall
    # of exactly 1 unit-day at the card's 10c storage rate, so the
    # fee is bps/1000 cents and 1500 bps is an exact half cent.
    seed_activity(conn)
    make_card(conn)
    contract = contracts.create_contract(
        conn,
        customer_code="ACME",
        valid_from="2026-01-31",
        valid_to="2026-01-31",
        committed_units_per_month=61,
        shortfall_fee_bps=fee_bps,
    )
    contracts.activate_contract(conn, contract["number"])
    preview = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    if expected_fee == 0:
        assert preview["contract_month_count"] == 0
        assert preview["zero_fee_count"] == 1
    else:
        assert preview["contract_months"][0]["shortfall_unit_days"] == 1
        assert preview["total_cents"] == expected_fee


def test_claim_unsettled_or_zero_month_refused(conn: sqlite3.Connection) -> None:
    contract = seeded_january(conn)
    customer_id = int(conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()["id"])
    cursor = conn.execute(
        "INSERT INTO invoices (customer_id, number, status, period_start, period_end, "
        "subtotal_cents, tax_cents, total_cents, paid_cents, created_at) "
        "VALUES (?, 'INV-2026-9002', 'draft', '2026-01-01', '2026-01-31', "
        "0, 0, 0, 0, '2026-02-01T00:00:00Z')",
        (customer_id,),
    )
    conn.commit()
    invoice_id = int(cursor.lastrowid or 0)
    base = {
        "contract_id": contract["id"],
        "contract_number": contract["number"],
        "month": "2026-01",
        "shortfall_unit_days": 840,
        "charge_cents": 3360,
        "window_end": "2026-01-31",
    }
    # February is outside the contract window entirely.
    with pytest.raises(ConflictError):
        shortfall_billing.claim_shortfall_charges(
            conn,
            invoice_id=invoice_id,
            invoice_number="INV-2026-9002",
            charges=[{**base, "month": "2026-02"}],
            customer_id=customer_id,
        )
    # A zero charge is malformed, never a free claim.
    with pytest.raises(ConflictError):
        shortfall_billing.claim_shortfall_charges(
            conn,
            invoice_id=invoice_id,
            invoice_number="INV-2026-9002",
            charges=[{**base, "charge_cents": 0}],
            customer_id=customer_id,
        )
    assert shortfall_billing.billed_shortfall(conn, include_released=True) == []


def test_release_is_idempotent_and_billed_filters(conn: sqlite3.Connection) -> None:
    contract = seeded_january(conn)
    invoice = billing_invoices.generate_invoice(conn, customer_code="ACME", **JANUARY)
    billing_invoices.void_invoice(conn, str(invoice["number"]))
    first = shortfall_billing.release_shortfall_charges(
        conn, invoice_number=str(invoice["number"]).lower()
    )
    assert first["released_count"] == 1
    second = shortfall_billing.release_shortfall_charges(
        conn, invoice_number=str(invoice["number"])
    )
    assert second["released_count"] == 0
    assert second["total_cents"] == 0
    assert shortfall_billing.billed_shortfall(conn) == []
    released = shortfall_billing.billed_shortfall(
        conn, invoice_number=str(invoice["number"]), include_released=True
    )
    assert len(released) == 1
    assert released[0]["active"] is False
    assert released[0]["contract_number"] == contract["number"]
    assert (
        shortfall_billing.billed_shortfall(conn, customer_code="ACME", include_released=True)
        == released
    )
    with pytest.raises(ValidationError):
        shortfall_billing.billed_shortfall(conn, include_released="yes")  # type: ignore[arg-type]


def test_shortfall_seeded_totals_reconcile(conn: sqlite3.Connection) -> None:
    # Two customers, three settled months between them; preview,
    # unbilled, and the generated invoice must all agree, and
    # billing drains the unbilled report to zero.
    seed_activity(conn)
    make_card(conn)
    january_contract(conn)
    seed_customer(conn, "BETA", now="2026-01-01T00:00:00Z")
    beta = contracts.create_contract(
        conn,
        customer_code="BETA",
        valid_from="2026-01-01",
        valid_to="2026-02-28",
        committed_units_per_month=50,
        shortfall_fee_bps=10000,
    )
    contracts.activate_contract(conn, beta["number"])
    unbilled = shortfall_billing.unbilled_shortfall(conn, as_of="2026-03-15")
    # ACME Jan 3360; BETA stores nothing: Jan 50*31*10 = 15500,
    # Feb 50*28*10 = 14000 at the card rate and full fee bps.
    assert unbilled["contract_month_count"] == 3
    assert unbilled["total_cents"] == 3360 + 15_500 + 14_000
    assert sum(unbilled["bucket_cents"].values()) == unbilled["total_cents"]
    for code, expected in (("ACME", 3360), ("BETA", 29_500)):
        preview = shortfall_billing.preview_shortfall_billing(
            conn, customer_code=code, period_start="2026-01-01", period_end="2026-02-28"
        )
        assert preview["total_cents"] == expected
        assert sum(line["amount_cents"] for line in preview["lines"]) == expected
        invoice = billing_invoices.generate_invoice(
            conn, customer_code=code, period_start="2026-01-01", period_end="2026-02-28"
        )
        billed_lines = [line for line in invoice["lines"] if line["kind"] == "shortfall"]
        assert sum(line["amount_cents"] for line in billed_lines) == expected
    drained = shortfall_billing.unbilled_shortfall(conn, as_of="2026-03-15")
    assert drained["contract_month_count"] == 0
    assert drained["total_cents"] == 0
    assert len(shortfall_billing.billed_shortfall(conn)) == 3
