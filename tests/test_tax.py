"""Service tests for jurisdiction tax rules, profiles, and invoice tax."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date

import pytest

from frostline import billing, billing_extras_runs, billing_invoices, tax, tax_reports
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.tax_schema import apply_tax_schema
from helpers import seed_customer

NOW = "2026-01-01T00:00:00Z"


def seed_activity(conn: sqlite3.Connection, code: str = "ACME") -> int:
    """100 units received Jan 1 and still stored on Jan 10.

    January 1-10 prices 1000 unit-days of storage plus 100 receiving
    units; at the fixture card that is 10000 + 5000 = 15000 cents.
    """
    customer_id = seed_customer(conn, code, now=NOW)
    cursor = conn.execute(
        "INSERT INTO products (customer_id, sku, name, created_at) VALUES (?, 'PEAS', 'Peas', ?)",
        (customer_id, NOW),
    )
    product_id = int(cursor.lastrowid or 0)
    cursor = conn.execute(
        "INSERT INTO lots (product_id, lot_code, created_at) VALUES (?, 'L1', ?)",
        (product_id, NOW),
    )
    lot_id = int(cursor.lastrowid or 0)
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
        "VALUES ('receive', ?, 100, '2026-01-01T08:00:00Z')",
        (lot_id,),
    )
    conn.commit()
    return customer_id


def make_card(conn: sqlite3.Connection, **overrides: object) -> dict:
    params: dict = {
        "name": "Standard 2026",
        "effective_from": "2026-01-01",
        "storage_cents_per_unit_day": 10,
        "receiving_cents_per_unit": 50,
        "picking_cents_per_unit": 30,
        "shipping_cents_per_order": 500,
        "min_charge_cents": 0,
        "tax_rate_bps": 1000,
    }
    params.update(overrides)
    return billing.create_rate_card(conn, **params)


@pytest.fixture()
def tconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_tax_schema(conn)
    seed_activity(conn)
    make_card(conn)
    tax.create_jurisdiction(conn, code="CA-ON", name="Ontario, Canada")
    yield conn


def preview(conn: sqlite3.Connection, code: str = "ACME") -> dict:
    return billing.preview_charges(
        conn, customer_code=code, period_start="2026-01-01", period_end="2026-01-10"
    )


# -- schema guard and fallback ---------------------------------------


def test_tax_services_require_schema(conn: sqlite3.Connection) -> None:
    for table in (
        "invoice_tax_lines",
        "customer_tax_profiles",
        "tax_rules",
        "tax_jurisdictions",
    ):
        conn.execute(f"DROP TABLE {table}")
    with pytest.raises(DatabaseError):
        tax.create_jurisdiction(conn, code="CA-ON", name="Ontario")
    with pytest.raises(DatabaseError):
        tax_reports.tax_report(conn, period_start="2026-01-01", period_end="2026-01-31")


def test_preview_without_tax_tables_uses_card_rate(conn: sqlite3.Connection) -> None:
    seed_activity(conn)
    make_card(conn)
    result = preview(conn)
    assert result["subtotal_cents"] == 15_000
    assert result["tax_cents"] == 1_500
    assert result["tax_rate_bps"] == 1000
    assert result["tax_breakdown"] == []
    assert result["tax_jurisdiction_code"] is None


def test_preview_without_profile_uses_card_rate(tconn: sqlite3.Connection) -> None:
    result = preview(tconn)
    assert result["tax_cents"] == 1_500
    assert result["tax_breakdown"] == []


# -- jurisdictions and rules -----------------------------------------


def test_jurisdiction_lifecycle(tconn: sqlite3.Connection) -> None:
    with pytest.raises(ConflictError):
        tax.create_jurisdiction(tconn, code="ca-on", name="Duplicate")
    with pytest.raises(NotFoundError):
        tax.get_jurisdiction(tconn, "XX")
    retired = tax.retire_jurisdiction(tconn, "CA-ON")
    assert retired["status"] == "retired"
    assert tax.retire_jurisdiction(tconn, "CA-ON")["status"] == "retired"
    with pytest.raises(StateError):
        tax.create_rule(
            tconn,
            jurisdiction_code="CA-ON",
            charge_kind="all",
            rate_bps=1300,
            valid_from="2026-01-01",
        )
    with pytest.raises(StateError):
        tax.set_profile(tconn, customer_code="ACME", jurisdiction_code="CA-ON")


def test_rule_overlap_guard(tconn: sqlite3.Connection) -> None:
    tax.create_rule(
        tconn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=500,
        valid_from="2026-01-01",
        valid_to="2026-06-30",
    )
    with pytest.raises(ConflictError):
        tax.create_rule(
            tconn,
            jurisdiction_code="CA-ON",
            charge_kind="storage",
            rate_bps=600,
            valid_from="2026-06-30",
        )
    # Adjacent window and a different kind may overlap freely.
    tax.create_rule(
        tconn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=600,
        valid_from="2026-07-01",
    )
    tax.create_rule(
        tconn,
        jurisdiction_code="CA-ON",
        charge_kind="all",
        rate_bps=1300,
        valid_from="2026-01-01",
    )
    rules = tax.list_rules(tconn, jurisdiction_code="CA-ON", on_date="2026-03-01")
    assert {(r["charge_kind"], r["rate_bps"]) for r in rules} == {
        ("storage", 500),
        ("all", 1300),
    }


def test_rule_retire_frees_window(tconn: sqlite3.Connection) -> None:
    rule = tax.create_rule(
        tconn,
        jurisdiction_code="CA-ON",
        charge_kind="all",
        rate_bps=1300,
        valid_from="2026-01-01",
    )
    assert tax.retire_rule(tconn, int(rule["id"]))["status"] == "retired"
    assert tax.retire_rule(tconn, int(rule["id"]))["status"] == "retired"
    replacement = tax.create_rule(
        tconn,
        jurisdiction_code="CA-ON",
        charge_kind="all",
        rate_bps=1400,
        valid_from="2026-01-01",
    )
    assert replacement["rate_bps"] == 1400
    with pytest.raises(NotFoundError):
        tax.get_rule(tconn, 9999)


def test_rule_validation(tconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        tax.create_rule(
            tconn,
            jurisdiction_code="CA-ON",
            charge_kind="all",
            rate_bps=10_001,
            valid_from="2026-01-01",
        )
    with pytest.raises(ValidationError):
        tax.create_rule(
            tconn,
            jurisdiction_code="CA-ON",
            charge_kind="bogus",
            rate_bps=100,
            valid_from="2026-01-01",
        )
    with pytest.raises(ValidationError):
        tax.create_rule(
            tconn,
            jurisdiction_code="CA-ON",
            charge_kind="all",
            rate_bps=100,
            valid_from="2026-02-01",
            valid_to="2026-01-01",
        )


# -- profiles ---------------------------------------------------------


def test_profile_set_show_clear(tconn: sqlite3.Connection) -> None:
    assert tax.get_profile(tconn, "ACME") is None
    profile = tax.set_profile(tconn, customer_code="acme", jurisdiction_code="CA-ON")
    assert profile["customer_code"] == "ACME"
    assert profile["exempt"] is False
    assert tax.get_profile(tconn, "ACME")["jurisdiction_code"] == "CA-ON"  # type: ignore[index]
    assert tax.clear_profile(tconn, "ACME")["cleared"] is True
    assert tax.clear_profile(tconn, "ACME")["cleared"] is False
    assert tax.get_profile(tconn, "ACME") is None


def test_profile_exemption_validation(tconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        tax.set_profile(tconn, customer_code="ACME", jurisdiction_code="CA-ON", exempt=True)
    with pytest.raises(ValidationError):
        tax.set_profile(
            tconn,
            customer_code="ACME",
            jurisdiction_code="CA-ON",
            exempt=True,
            exemption_certificate="EX-1",
        )
    with pytest.raises(ValidationError):
        tax.set_profile(
            tconn,
            customer_code="ACME",
            jurisdiction_code="CA-ON",
            exemption_certificate="EX-1",
            exemption_expires_on="2027-01-01",
        )
    with pytest.raises(NotFoundError):
        tax.set_profile(tconn, customer_code="NOPE", jurisdiction_code="CA-ON")


# -- invoice tax computation ------------------------------------------


def test_preview_per_kind_rules_beat_all_and_fallback(tconn: sqlite3.Connection) -> None:
    tax.create_rule(
        tconn,
        jurisdiction_code="CA-ON",
        charge_kind="all",
        rate_bps=1300,
        valid_from="2026-01-01",
    )
    tax.create_rule(
        tconn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=0,
        valid_from="2026-01-01",
    )
    tax.set_profile(tconn, customer_code="ACME", jurisdiction_code="CA-ON")
    result = preview(tconn)
    # Storage 10000 at 0%, receiving 5000 at the 13% all-rule.
    assert result["tax_cents"] == 650
    assert result["tax_rate_bps"] is None
    assert result["tax_jurisdiction_code"] == "CA-ON"
    by_kind = {e["charge_kind"]: e for e in result["tax_breakdown"]}
    assert by_kind["storage"]["source"] == "rule"
    assert by_kind["storage"]["tax_cents"] == 0
    assert by_kind["receiving"]["source"] == "all_rule"
    assert by_kind["receiving"]["rate_bps"] == 1300


def test_preview_uncovered_kind_falls_back_to_card(tconn: sqlite3.Connection) -> None:
    tax.create_rule(
        tconn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=2000,
        valid_from="2026-01-01",
    )
    tax.set_profile(tconn, customer_code="ACME", jurisdiction_code="CA-ON")
    result = preview(tconn)
    # Storage 10000 at 20% = 2000; receiving uncovered, card 10% = 500.
    assert result["tax_cents"] == 2_500
    by_kind = {e["charge_kind"]: e for e in result["tax_breakdown"]}
    assert by_kind["receiving"]["source"] == "rate_card"
    assert by_kind["receiving"]["rate_bps"] == 1000
    assert "no CA-ON rule covers receiving" in by_kind["receiving"]["reason"]


def test_preview_rule_window_uses_period_end(tconn: sqlite3.Connection) -> None:
    tax.create_rule(
        tconn,
        jurisdiction_code="CA-ON",
        charge_kind="all",
        rate_bps=2000,
        valid_from="2025-01-01",
        valid_to="2026-01-09",
    )
    tax.set_profile(tconn, customer_code="ACME", jurisdiction_code="CA-ON")
    # The rule expired the day before the period end, so both kinds
    # fall back to the card rate.
    result = preview(tconn)
    assert result["tax_cents"] == 1_500
    assert {e["source"] for e in result["tax_breakdown"]} == {"rate_card"}


def test_exempt_profile_taxes_zero_with_reason(tconn: sqlite3.Connection) -> None:
    tax.set_profile(
        tconn,
        customer_code="ACME",
        jurisdiction_code="CA-ON",
        exempt=True,
        exemption_certificate="EX-441",
        exemption_expires_on="2026-01-10",
    )
    result = preview(tconn)
    assert result["tax_cents"] == 0
    assert result["total_cents"] == result["subtotal_cents"]
    assert result["tax_exempt"] is True
    assert {e["source"] for e in result["tax_breakdown"]} == {"exempt"}
    assert "EX-441" in result["tax_breakdown"][0]["reason"]


def test_expired_exemption_refuses_invoice(tconn: sqlite3.Connection) -> None:
    tax.set_profile(
        tconn,
        customer_code="ACME",
        jurisdiction_code="CA-ON",
        exempt=True,
        exemption_certificate="EX-441",
        exemption_expires_on="2026-01-09",
    )
    with pytest.raises(StateError, match="expired on 2026-01-09"):
        preview(tconn)
    with pytest.raises(StateError, match="expired"):
        billing_invoices.generate_invoice(
            tconn,
            customer_code="ACME",
            period_start="2026-01-01",
            period_end="2026-01-10",
        )


def test_compute_tax_groups_kinds_and_rounds_half_up(
    tconn: sqlite3.Connection,
) -> None:
    tax.create_rule(
        tconn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=500,
        valid_from="2026-01-01",
    )
    tax.set_profile(tconn, customer_code="ACME", jurisdiction_code="CA-ON")
    customer_id = int(tconn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()[0])
    computed = tax.compute_tax(
        tconn,
        customer_id=customer_id,
        lines=[
            {"kind": "storage", "amount_cents": 525},
            {"kind": "storage", "amount_cents": 525},
        ],
        on_date=date(2026, 1, 10),
        fallback_bps=1000,
    )
    assert computed is not None
    # Grouped 1050 at 5% is 52.5, half-up to 53 (per line: 26 + 26).
    assert computed["tax_cents"] == 53
    assert len(computed["breakdown"]) == 1


# -- persistence, adjustment, report -----------------------------------


def _profile_with_rules(conn: sqlite3.Connection) -> None:
    tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="all",
        rate_bps=1300,
        valid_from="2026-01-01",
    )
    tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=0,
        valid_from="2026-01-01",
    )
    tax.set_profile(conn, customer_code="ACME", jurisdiction_code="CA-ON")


def test_generate_persists_breakdown_and_adjustment_reprices(
    tconn: sqlite3.Connection,
) -> None:
    _profile_with_rules(tconn)
    invoice = billing_invoices.generate_invoice(
        tconn,
        customer_code="ACME",
        period_start="2026-01-01",
        period_end="2026-01-10",
    )
    assert invoice["tax_cents"] == 650
    assert invoice["tax_rate_bps"] is None
    assert invoice["tax_jurisdiction_code"] == "CA-ON"
    assert {e["charge_kind"] for e in invoice["tax_breakdown"]} == {
        "storage",
        "receiving",
    }
    # A 1000-cent adjustment taxes at the stored all-rule rate (13%).
    adjusted = billing_invoices.add_adjustment(
        tconn, str(invoice["number"]), amount_cents=1000, description="forklift fee"
    )
    assert adjusted["subtotal_cents"] == 16_000
    assert adjusted["tax_cents"] == 650 + 130
    by_kind = {e["charge_kind"]: e for e in adjusted["tax_breakdown"]}
    assert by_kind["adjustment"]["rate_bps"] == 1300
    assert by_kind["adjustment"]["tax_cents"] == 130


def test_prorated_preview_taxes_per_segment(tconn: sqlite3.Connection) -> None:
    _profile_with_rules(tconn)
    make_card(
        tconn,
        name="February rise",
        effective_from="2026-01-06",
        storage_cents_per_unit_day=20,
    )
    result = billing_extras_runs.preview_charges_prorated(
        tconn,
        customer_code="ACME",
        period_start="2026-01-01",
        period_end="2026-01-10",
    )
    # Storage stays 0% in both segments; receiving (Jan 1 segment)
    # taxes at the 13% all-rule. Segment storage: 500 unit-days at
    # 10c, then 500 at 20c.
    assert result["subtotal_cents"] == 5_000 + 10_000 + 5_000
    assert result["tax_cents"] == 650
    assert result["tax_rate_bps"] is None
    by_kind = {e["charge_kind"]: e for e in result["tax_breakdown"]}
    assert by_kind["storage"]["taxable_cents"] == 15_000
    assert by_kind["storage"]["tax_cents"] == 0
    invoice = billing_extras_runs.generate_invoice_prorated(
        tconn,
        customer_code="ACME",
        period_start="2026-01-01",
        period_end="2026-01-10",
    )
    assert invoice["tax_cents"] == 650
    assert invoice["tax_jurisdiction_code"] == "CA-ON"


def test_tax_report_reconciles_issued_invoices(tconn: sqlite3.Connection) -> None:
    _profile_with_rules(tconn)
    seed_activity(tconn, "BETA")
    profile_invoice = billing_invoices.generate_invoice(
        tconn,
        customer_code="ACME",
        period_start="2026-01-01",
        period_end="2026-01-10",
    )
    card_invoice = billing_invoices.generate_invoice(
        tconn,
        customer_code="BETA",
        period_start="2026-01-01",
        period_end="2026-01-10",
    )
    # Drafts are not tax documents yet.
    report = tax_reports.tax_report(tconn, period_start="2026-01-01", period_end="2026-01-31")
    assert report["total_tax_cents"] == 0
    billing_invoices.issue_invoice(
        tconn, str(profile_invoice["number"]), issued_at="2026-01-15T09:00:00Z"
    )
    billing_invoices.issue_invoice(
        tconn, str(card_invoice["number"]), issued_at="2026-01-16T09:00:00Z"
    )
    report = tax_reports.tax_report(tconn, period_start="2026-01-01", period_end="2026-01-31")
    rows = {(r["jurisdiction_code"], r["charge_kind"]): r for r in report["rows"]}
    assert rows[("CA-ON", "receiving")]["tax_cents"] == 650
    assert rows[("CA-ON", "storage")]["taxable_cents"] == 10_000
    assert report["unassigned_invoices"] == 1
    assert report["unassigned_tax_cents"] == 1_500
    assert report["total_tax_cents"] == 650 + 1_500
    # Narrowed to the jurisdiction, the unassigned tax drops out.
    narrowed = tax_reports.tax_report(
        tconn,
        period_start="2026-01-01",
        period_end="2026-01-31",
        jurisdiction_code="CA-ON",
    )
    assert narrowed["total_tax_cents"] == 650
    # Issue-date membership: February sees neither invoice.
    february = tax_reports.tax_report(tconn, period_start="2026-02-01", period_end="2026-02-28")
    assert february["total_tax_cents"] == 0
    assert february["rows"] == []
