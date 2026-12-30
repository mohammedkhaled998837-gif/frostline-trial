"""Contract shortfall invoicing: preview, claim once, void, release.

Seeded like test_contracts: ACME stores 2260 unit-days in January
2026 against a 100-unit commitment (3100 committed unit-days), so
the January shortfall is 840 unit-days; at the tier storage rate
of 8c and a 5000 bps fee that is exactly 3360 cents.
"""

from __future__ import annotations

import calendar
import sqlite3

import pytest

from frostline import (
    billing,
    billing_extras_runs,
    billing_invoices,
    contracts,
    db,
    shortfall_billing,
)
from frostline.contracts_schema import apply_contracts_schema
from frostline.errors import ConflictError, DatabaseError, NotFoundError, StateError
from frostline.shortfall_billing_schema import apply_shortfall_billing_schema
from frostline.timeutil import today_utc
from helpers import seed_customer
from test_contracts import make_card, seed_activity

JANUARY = {"period_start": "2026-01-01", "period_end": "2026-01-31"}


@pytest.fixture(autouse=True)
def _shortfall_schema(conn: sqlite3.Connection) -> None:
    apply_contracts_schema(conn)
    apply_shortfall_billing_schema(conn)


def january_contract(conn: sqlite3.Connection, **overrides: object) -> dict:
    """Active January-only contract with the 8c storage tier."""
    params: dict = {
        "customer_code": "ACME",
        "valid_from": "2026-01-01",
        "valid_to": "2026-01-31",
        "committed_units_per_month": 100,
        "shortfall_fee_bps": 5000,
    }
    params.update(overrides)
    contract = contracts.create_contract(conn, **params)
    contracts.add_tier(
        conn,
        contract["number"],
        min_unit_days=2000,
        storage_cents_per_unit_day=8,
        picking_cents_per_unit=25,
    )
    return contracts.activate_contract(conn, contract["number"])


def seeded_january(conn: sqlite3.Connection, **overrides: object) -> dict:
    seed_activity(conn)
    make_card(conn)
    return january_contract(conn, **overrides)


def test_missing_table_typed_but_billing_still_prices(conn: sqlite3.Connection) -> None:
    seeded_january(conn)
    conn.execute("DROP TABLE contract_shortfall_billing")
    conn.commit()
    with pytest.raises(DatabaseError):
        shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    with pytest.raises(DatabaseError):
        shortfall_billing.unbilled_shortfall(conn)
    preview = billing.preview_charges(conn, customer_code="ACME", **JANUARY)
    assert preview["shortfall_cents"] == 0
    assert all(line["kind"] != "shortfall" for line in preview["lines"])


def test_preview_joins_billing_preview(conn: sqlite3.Connection) -> None:
    contract = seeded_january(conn)
    preview = billing.preview_charges(conn, customer_code="ACME", **JANUARY)
    assert preview["shortfall_cents"] == 3360
    assert preview["shortfall_contract_months"] == [
        {
            "contract_id": contract["id"],
            "contract_number": contract["number"],
            "month": "2026-01",
            "shortfall_unit_days": 840,
            "charge_cents": 3360,
            "window_end": "2026-01-31",
        }
    ]
    shortfall_lines = [line for line in preview["lines"] if line["kind"] == "shortfall"]
    assert len(shortfall_lines) == 1
    assert shortfall_lines[0]["amount_cents"] == 3360
    # Tier storage/picking, card receiving/shipping, plus shortfall;
    # tax is the card's 1000 bps on the whole subtotal.
    assert preview["subtotal_cents"] == 2260 * 8 + 100 * 50 + 40 * 25 + 500 + 3360
    assert preview["tax_cents"] == preview["subtotal_cents"] // 10

    standalone = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    assert standalone["total_cents"] == 3360
    assert standalone["contract_month_count"] == 1
    assert standalone["zero_fee_count"] == 0
    assert standalone["unpriced_count"] == 0
    assert standalone["contract_months"][0]["fee_display"] == "USD 33.60"


def test_generate_claims_once(conn: sqlite3.Connection) -> None:
    contract = seeded_january(conn)
    invoice = billing_invoices.generate_invoice(conn, customer_code="ACME", **JANUARY)
    kinds = [line["kind"] for line in invoice["lines"]]
    assert kinds.count("shortfall") == 1

    billed = shortfall_billing.billed_shortfall(conn)
    assert len(billed) == 1
    assert billed[0]["contract_number"] == contract["number"]
    assert billed[0]["month"] == "2026-01"
    assert billed[0]["invoice_number"] == invoice["number"]
    assert billed[0]["charge_cents"] == 3360
    assert billed[0]["active"] is True

    # Charged once: the next preview and the unbilled report are clean.
    preview = billing.preview_charges(conn, customer_code="ACME", **JANUARY)
    assert preview["shortfall_cents"] == 0
    assert (
        shortfall_billing.unbilled_shortfall(conn, customer_code="ACME")["contract_month_count"]
        == 0
    )
    second = billing_invoices.generate_invoice(conn, customer_code="ACME", force=True, **JANUARY)
    assert all(line["kind"] != "shortfall" for line in second["lines"])
    assert len(shortfall_billing.billed_shortfall(conn)) == 1


def test_void_releases_for_rebilling(conn: sqlite3.Connection) -> None:
    seeded_january(conn)
    first = billing_invoices.generate_invoice(conn, customer_code="ACME", **JANUARY)
    with pytest.raises(StateError):
        shortfall_billing.release_shortfall_charges(conn, invoice_number=str(first["number"]))
    billing_invoices.void_invoice(conn, str(first["number"]))

    # Billable again even before an explicit release...
    preview = billing.preview_charges(conn, customer_code="ACME", **JANUARY)
    assert preview["shortfall_cents"] == 3360
    # ...and the explicit release records the cleanup.
    released = shortfall_billing.release_shortfall_charges(
        conn, invoice_number=str(first["number"]), reason="wrong period"
    )
    assert released["released_count"] == 1
    assert released["total_cents"] == 3360

    second = billing_invoices.generate_invoice(conn, customer_code="ACME", force=True, **JANUARY)
    assert any(line["kind"] == "shortfall" for line in second["lines"])
    links = shortfall_billing.billed_shortfall(conn, include_released=True)
    assert len(links) == 2
    assert sum(1 for link in links if link["active"]) == 1
    with pytest.raises(NotFoundError):
        shortfall_billing.release_shortfall_charges(conn, invoice_number="INV-2026-9999")


def test_unbilled_aging_and_unpriced(conn: sqlite3.Connection) -> None:
    contract = seeded_january(conn)
    report = shortfall_billing.unbilled_shortfall(conn, customer_code="ACME", as_of="2026-03-15")
    assert report["contract_month_count"] == 1
    assert report["total_cents"] == 3360
    # Window ended Jan 31; Mar 15 is 43 days later.
    assert report["buckets"] == {"0-7": 0, "8-30": 0, "31-90": 1, "90+": 0}
    assert report["bucket_cents"]["31-90"] == 3360
    entry = report["contract_months"][0]
    assert entry["contract_number"] == contract["number"]
    assert entry["age_days"] == 43
    assert report["unpriced_count"] == 0


def test_unpriced_month_reported_not_billed(conn: sqlite3.Connection) -> None:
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
    # No rate card and no tier: the fee cannot be priced honestly.
    preview = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    assert preview["contract_month_count"] == 0
    assert preview["unpriced_count"] == 1
    assert preview["total_cents"] == 0
    report = shortfall_billing.unbilled_shortfall(conn, as_of="2026-02-15")
    assert report["contract_month_count"] == 0
    assert report["unpriced_count"] == 1
    assert report["unpriced"][0]["fee_cents"] is None


def test_fulfilled_month_counts_zero_never_linked(conn: sqlite3.Connection) -> None:
    seeded_january(conn, committed_units_per_month=10)
    preview = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    assert preview["contract_month_count"] == 0
    assert preview["zero_fee_count"] == 1
    invoice = billing_invoices.generate_invoice(conn, customer_code="ACME", **JANUARY)
    assert all(line["kind"] != "shortfall" for line in invoice["lines"])
    assert shortfall_billing.billed_shortfall(conn, include_released=True) == []


def test_unsettled_and_out_of_period_months_excluded(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    # The current calendar month is still running: its window has
    # not fully elapsed, so no fee is priced early on partial actuals.
    today = today_utc()
    month_start = today.replace(day=1)
    month_end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    running = contracts.create_contract(
        conn,
        customer_code="ACME",
        valid_from=month_start.isoformat(),
        valid_to=month_end.isoformat(),
        committed_units_per_month=100,
        shortfall_fee_bps=5000,
    )
    contracts.activate_contract(conn, running["number"])
    preview = shortfall_billing.preview_shortfall_billing(
        conn,
        customer_code="ACME",
        period_start=month_start.isoformat(),
        period_end=month_end.isoformat(),
    )
    assert preview["contract_month_count"] == 0

    # January's fee belongs to a period containing Jan 31, not February's.
    january_contract(conn)
    february = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-02-01", period_end="2026-02-28"
    )
    assert february["shortfall_cents"] == 0
    unbilled = shortfall_billing.unbilled_shortfall(conn, customer_code="ACME", as_of="2026-02-15")
    assert unbilled["contract_month_count"] == 1
    assert unbilled["contract_months"][0]["month"] == "2026-01"


def test_draft_and_cancelled_never_bill_expired_does(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    draft = contracts.create_contract(
        conn,
        customer_code="ACME",
        valid_from="2026-01-01",
        valid_to="2026-01-31",
        committed_units_per_month=100,
        shortfall_fee_bps=5000,
    )
    preview = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    assert preview["contract_month_count"] == 0
    contracts.terminate_contract(conn, draft["number"], reason="withdrew")
    preview = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    assert preview["contract_month_count"] == 0

    contract = january_contract(conn)
    contracts.expire_contract(conn, contract["number"], on_date="2026-02-01")
    preview = shortfall_billing.preview_shortfall_billing(conn, customer_code="ACME", **JANUARY)
    # Expired contracts still settle, priced at the card rate (the
    # tier only prices while the contract is active): 840*10*0.5.
    assert preview["total_cents"] == 4200


def test_two_months_bill_together(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    contract = contracts.create_contract(
        conn,
        customer_code="ACME",
        valid_from="2026-01-01",
        valid_to="2026-02-28",
        committed_units_per_month=100,
        shortfall_fee_bps=5000,
    )
    contracts.add_tier(
        conn,
        contract["number"],
        min_unit_days=2000,
        storage_cents_per_unit_day=8,
        picking_cents_per_unit=25,
    )
    contracts.activate_contract(conn, contract["number"])
    preview = shortfall_billing.preview_shortfall_billing(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-02-28"
    )
    # January 3360 at the tier rate; February stores 60*28=1680
    # unit-days, below the tier, so the card's 10c prices the
    # 1120-unit-day shortfall: 1120 * 10 * 0.5 = 5600.
    assert [m["month"] for m in preview["contract_months"]] == ["2026-01", "2026-02"]
    assert preview["total_cents"] == 3360 + 5600
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-02-28"
    )
    assert sum(1 for line in invoice["lines"] if line["kind"] == "shortfall") == 2
    assert len(shortfall_billing.billed_shortfall(conn)) == 2


def test_prorated_preview_and_generate_claim(conn: sqlite3.Connection) -> None:
    seeded_january(conn)
    billing.create_rate_card(
        conn,
        name="Standard 2026 H2",
        effective_from="2026-01-16",
        storage_cents_per_unit_day=12,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        tax_rate_bps=1000,
    )
    preview = billing_extras_runs.preview_charges_prorated(conn, customer_code="ACME", **JANUARY)
    assert preview["prorated"] is True
    assert preview["shortfall_cents"] == 3360
    assert any(line["kind"] == "shortfall" for line in preview["lines"])
    invoice = billing_extras_runs.generate_invoice_prorated(conn, customer_code="ACME", **JANUARY)
    assert any(line["kind"] == "shortfall" for line in invoice["lines"])
    assert len(shortfall_billing.billed_shortfall(conn)) == 1
    again = billing_extras_runs.preview_charges_prorated(conn, customer_code="ACME", **JANUARY)
    assert again["shortfall_cents"] == 0


def _manual_invoice(conn: sqlite3.Connection, customer_id: int) -> int:
    cursor = conn.execute(
        "INSERT INTO invoices (customer_id, number, status, period_start, period_end, "
        "subtotal_cents, tax_cents, total_cents, paid_cents, created_at) "
        "VALUES (?, 'INV-2026-9001', 'draft', '2026-01-01', '2026-01-31', "
        "0, 0, 0, 0, '2026-02-01T00:00:00Z')",
        (customer_id,),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def test_claim_rejects_tampered_and_foreign_refs(conn: sqlite3.Connection) -> None:
    contract = seeded_january(conn)
    customer_id = int(conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()["id"])
    invoice_id = _manual_invoice(conn, customer_id)
    good = {
        "contract_id": contract["id"],
        "contract_number": contract["number"],
        "month": "2026-01",
        "shortfall_unit_days": 840,
        "charge_cents": 3360,
        "window_end": "2026-01-31",
    }

    def claim(charges: list, **kwargs: object) -> list[str]:
        return shortfall_billing.claim_shortfall_charges(
            conn,
            invoice_id=invoice_id,
            invoice_number="INV-2026-9001",
            charges=charges,
            customer_id=customer_id,
            **kwargs,  # type: ignore[arg-type]
        )

    with pytest.raises(ConflictError):
        claim([{**good, "charge_cents": 3359}])
    # Duplicate refs are refused; inside a transaction (as invoice
    # persistence calls it) the first claim rolls back with it.
    with pytest.raises(ConflictError), db.transaction(conn):
        claim([good, dict(good)])
    with pytest.raises(ConflictError):
        claim([{**good, "contract_id": True}])
    with pytest.raises(ConflictError):
        claim([{**good, "month": "2026-13"}])
    with pytest.raises(ConflictError):
        claim(["not-a-ref"])  # type: ignore[list-item]
    other_id = seed_customer(conn, "BETA", now="2026-01-01T00:00:00Z")
    with pytest.raises(ConflictError):
        shortfall_billing.claim_shortfall_charges(
            conn,
            invoice_id=invoice_id,
            invoice_number="INV-2026-9001",
            charges=[good],
            customer_id=other_id,
        )
    # Nothing was linked by the refused claims; the honest one lands.
    assert shortfall_billing.billed_shortfall(conn, include_released=True) == []
    assert claim([good]) == [f"{contract['number']}:2026-01"]
    with pytest.raises(ConflictError):
        claim([good])
