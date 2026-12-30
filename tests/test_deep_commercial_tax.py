"""Deep boundary tests for tax rules, exemptions, and prorated tax."""

from __future__ import annotations

import random
import sqlite3
from datetime import date

import pytest

from commercial_helpers import (
    JANUARY,
    _commercial_schemas,
    make_card,
    seed_activity,
)
from frostline import billing, billing_extras_runs, billing_invoices, tax
from frostline.errors import StateError

__all__ = ["_commercial_schemas"]


# -- tax: per-kind rounding and rule windows ---------------------------


@pytest.fixture()
def tax_seeded(conn: sqlite3.Connection) -> int:
    customer_id = seed_activity(conn)
    make_card(conn)
    tax.create_jurisdiction(conn, code="CA-ON", name="Ontario, Canada")
    tax.set_profile(conn, customer_code="ACME", jurisdiction_code="CA-ON")
    return customer_id


def compute(
    conn: sqlite3.Connection,
    customer_id: int,
    lines: list[dict],
    *,
    on_date: date = date(2026, 1, 10),
    fallback_bps: int = 1000,
) -> dict:
    result = tax.compute_tax(
        conn,
        customer_id=customer_id,
        lines=lines,
        on_date=on_date,
        fallback_bps=fallback_bps,
    )
    assert result is not None
    return result


@pytest.mark.parametrize(
    ("taxable", "rate_bps", "expected"),
    [
        (1, 5000, 1),  # exactly half a cent rounds up
        (1, 4999, 0),  # just below half rounds down
        (3, 5000, 2),  # 1.5 rounds up
        (5, 1000, 1),  # 0.5 rounds up
        (15, 1000, 2),  # 1.5 rounds up
        (25, 1000, 3),  # 2.5 rounds up, never banker's
        (0, 1300, 0),
        (10_000, 10_000, 10_000),  # 100% rate
        (-5, 1000, -1),  # credit lines round half away from zero
        (-1, 4999, 0),
    ],
)
def test_tax_per_kind_half_up_boundaries(
    conn: sqlite3.Connection, tax_seeded: int, taxable: int, rate_bps: int, expected: int
) -> None:
    tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=rate_bps,
        valid_from="2026-01-01",
    )
    result = compute(conn, tax_seeded, [{"kind": "storage", "amount_cents": taxable}])
    assert result["tax_cents"] == expected
    assert result["breakdown"][0]["taxable_cents"] == taxable


def test_tax_groups_same_kind_but_not_across_kinds(
    conn: sqlite3.Connection, tax_seeded: int
) -> None:
    for kind in ("storage", "receiving"):
        tax.create_rule(
            conn,
            jurisdiction_code="CA-ON",
            charge_kind=kind,
            rate_bps=500,
            valid_from="2026-01-01",
        )
    # Same kind: 525 + 525 groups to 1050, tax 52.5 -> 53.
    grouped = compute(
        conn,
        tax_seeded,
        [
            {"kind": "storage", "amount_cents": 525},
            {"kind": "storage", "amount_cents": 525},
        ],
    )
    assert grouped["tax_cents"] == 53
    assert len(grouped["breakdown"]) == 1
    # Across kinds each 525 taxes alone: 26.25 -> 26, twice is 52.
    split = compute(
        conn,
        tax_seeded,
        [
            {"kind": "storage", "amount_cents": 525},
            {"kind": "receiving", "amount_cents": 525},
        ],
    )
    assert split["tax_cents"] == 52
    assert [entry["tax_cents"] for entry in split["breakdown"]] == [26, 26]


@pytest.mark.parametrize(
    ("on_date", "source", "rate"),
    [
        (date(2026, 1, 4), "rate_card", 1000),  # day before the rule
        (date(2026, 1, 5), "rule", 2000),  # first valid day
        (date(2026, 1, 20), "rule", 2000),  # last valid day
        (date(2026, 1, 21), "rate_card", 1000),  # day after expiry
    ],
)
def test_tax_rule_window_inclusive_edges(
    conn: sqlite3.Connection, tax_seeded: int, on_date: date, source: str, rate: int
) -> None:
    tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=2000,
        valid_from="2026-01-05",
        valid_to="2026-01-20",
    )
    result = compute(
        conn, tax_seeded, [{"kind": "storage", "amount_cents": 10_000}], on_date=on_date
    )
    entry = result["breakdown"][0]
    assert entry["source"] == source
    assert entry["rate_bps"] == rate
    assert result["tax_cents"] == 10_000 * rate // 10_000


def test_tax_fallback_source_and_reason_recorded(conn: sqlite3.Connection, tax_seeded: int) -> None:
    # No rules at all: every kind falls back, and says so.
    result = compute(
        conn,
        tax_seeded,
        [
            {"kind": "storage", "amount_cents": 10_000},
            {"kind": "detention", "amount_cents": 2975},
        ],
        fallback_bps=875,
    )
    assert result["tax_cents"] == 875 + 260  # 2975 * 8.75% = 260.3125
    for entry in result["breakdown"]:
        assert entry["source"] == "rate_card"
        assert entry["rate_bps"] == 875
        assert entry["reason"] == (f"no CA-ON rule covers {entry['charge_kind']} on 2026-01-10")


def test_tax_fallback_zero_rate_still_recorded(conn: sqlite3.Connection, tax_seeded: int) -> None:
    result = compute(
        conn,
        tax_seeded,
        [{"kind": "storage", "amount_cents": 10_000}],
        fallback_bps=0,
    )
    assert result["tax_cents"] == 0
    assert result["breakdown"][0]["source"] == "rate_card"
    assert result["breakdown"][0]["rate_bps"] == 0


def test_tax_kind_rule_beats_all_rule_at_same_window(
    conn: sqlite3.Connection, tax_seeded: int
) -> None:
    tax.create_rule(
        conn, jurisdiction_code="CA-ON", charge_kind="all", rate_bps=1300, valid_from="2026-01-01"
    )
    tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=500,
        valid_from="2026-01-01",
    )
    result = compute(
        conn,
        tax_seeded,
        [
            {"kind": "storage", "amount_cents": 10_000},
            {"kind": "picking", "amount_cents": 10_000},
        ],
    )
    by_kind = {entry["charge_kind"]: entry for entry in result["breakdown"]}
    assert (by_kind["storage"]["source"], by_kind["storage"]["tax_cents"]) == ("rule", 500)
    assert (by_kind["picking"]["source"], by_kind["picking"]["tax_cents"]) == (
        "all_rule",
        1300,
    )


# -- tax: exemption expiry and prorated segments -----------------------


@pytest.mark.parametrize(
    ("expires", "refused"),
    [("2026-01-09", True), ("2026-01-10", False), ("2026-01-11", False)],
)
def test_exemption_expiry_equality_against_tax_date(
    conn: sqlite3.Connection, expires: str, refused: bool
) -> None:
    seed_activity(conn)
    make_card(conn)
    tax.create_jurisdiction(conn, code="CA-ON", name="Ontario, Canada")
    tax.set_profile(
        conn,
        customer_code="ACME",
        jurisdiction_code="CA-ON",
        exempt=True,
        exemption_certificate="EX-9",
        exemption_expires_on=expires,
    )
    # Preview period ends Jan 10, which is the tax date.
    if refused:
        with pytest.raises(StateError, match="expired"):
            billing.preview_charges(
                conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
            )
    else:
        preview = billing.preview_charges(
            conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
        )
        assert preview["tax_cents"] == 0
        assert preview["tax_exempt"] is True


def test_prorated_segments_tax_at_segment_end_rules(
    conn: sqlite3.Connection, tax_seeded: int
) -> None:
    # Card change on Jan 6 splits the period; the storage rule also
    # changes that day, so each segment must tax at its own end date.
    make_card(conn, name="January rise", effective_from="2026-01-06", storage_cents_per_unit_day=20)
    tax.create_rule(
        conn, jurisdiction_code="CA-ON", charge_kind="all", rate_bps=1000, valid_from="2026-01-01"
    )
    tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=0,
        valid_from="2026-01-01",
        valid_to="2026-01-05",
    )
    tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind="storage",
        rate_bps=2000,
        valid_from="2026-01-06",
    )
    result = billing_extras_runs.preview_charges_prorated(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    # Segment 1: storage 500ud*10=5000 at 0%, receiving 5000 at 10%.
    # Segment 2: storage 500ud*20=10000 at 20%.
    assert result["subtotal_cents"] == 20_000
    assert result["tax_cents"] == 500 + 2000
    assert [segment["tax_cents"] for segment in result["segments"]] == [500, 2000]
    storage_rows = [entry for entry in result["tax_breakdown"] if entry["charge_kind"] == "storage"]
    # Different rates stay separate rows in the merged breakdown.
    assert {(row["rate_bps"], row["taxable_cents"], row["tax_cents"]) for row in storage_rows} == {
        (0, 5000, 0),
        (2000, 10_000, 2000),
    }
    invoice = billing_extras_runs.generate_invoice_prorated(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    assert invoice["total_cents"] == invoice["subtotal_cents"] + invoice["tax_cents"]
    assert sum(entry["tax_cents"] for entry in invoice["tax_breakdown"]) == invoice["tax_cents"]


def test_prorated_exemption_expiring_mid_period_refuses(
    conn: sqlite3.Connection,
) -> None:
    seed_activity(conn)
    make_card(conn)
    make_card(conn, name="January rise", effective_from="2026-01-06", storage_cents_per_unit_day=20)
    tax.create_jurisdiction(conn, code="CA-ON", name="Ontario, Canada")
    tax.set_profile(
        conn,
        customer_code="ACME",
        jurisdiction_code="CA-ON",
        exempt=True,
        exemption_certificate="EX-9",
        exemption_expires_on="2026-01-05",
    )
    # First segment ends on the expiry day and is fine; the second
    # segment's tax date is past it, so the whole preview refuses.
    with pytest.raises(StateError, match="expired on 2026-01-05"):
        billing_extras_runs.preview_charges_prorated(
            conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
        )


# -- seeded invariant: invoice totals reconcile ------------------------


def test_seeded_invoice_totals_reconcile_with_breakdown(
    conn: sqlite3.Connection,
) -> None:
    rng = random.Random(20261226)
    make_card(conn, tax_rate_bps=875)
    for index in range(12):
        code = f"CUST{index:02d}"
        units = rng.choice([25, 40, 63, 100, 137, 250])
        seed_activity(conn, code, units=units)
        jurisdiction = f"J-{index:02d}"
        tax.create_jurisdiction(conn, code=jurisdiction, name=f"Jurisdiction {index}")
        exempt = index % 4 == 3
        if exempt:
            tax.set_profile(
                conn,
                customer_code=code,
                jurisdiction_code=jurisdiction,
                exempt=True,
                exemption_certificate=f"EX-{index}",
                exemption_expires_on="2026-12-31",
            )
        else:
            tax.set_profile(conn, customer_code=code, jurisdiction_code=jurisdiction)
            # Cover some kinds with rules, leave others to fallback.
            for kind in rng.sample(["storage", "receiving", "picking", "all"], k=index % 3):
                tax.create_rule(
                    conn,
                    jurisdiction_code=jurisdiction,
                    charge_kind=kind,
                    rate_bps=rng.choice([0, 250, 500, 1300, 2000]),
                    valid_from="2026-01-01",
                )
        invoice = billing_invoices.generate_invoice(conn, customer_code=code, **JANUARY)
        lines_total = sum(line["amount_cents"] for line in invoice["lines"])
        breakdown_tax = sum(entry["tax_cents"] for entry in invoice["tax_breakdown"])
        breakdown_taxable = sum(entry["taxable_cents"] for entry in invoice["tax_breakdown"])
        assert invoice["subtotal_cents"] == lines_total, code
        assert invoice["tax_cents"] == breakdown_tax, code
        assert breakdown_taxable == lines_total, code
        assert invoice["total_cents"] == lines_total + breakdown_tax, code
        assert invoice["tax_exempt"] is exempt, code
        if exempt:
            assert invoice["tax_cents"] == 0, code
        # The persisted snapshot reconciles the same way.
        stored = conn.execute(
            "SELECT COALESCE(SUM(tax_cents), 0) AS tax, "
            "COALESCE(SUM(taxable_cents), 0) AS taxable FROM invoice_tax_lines "
            "WHERE invoice_id = (SELECT id FROM invoices WHERE number = ?)",
            (invoice["number"],),
        ).fetchone()
        assert stored["tax"] == invoice["tax_cents"], code
        assert stored["taxable"] == invoice["subtotal_cents"], code
