"""Deep boundary tests: shortfall tax fallback chain.

Split from test_deep_ops10.py at the domain seam; pins rule windows,
grouping-before-rounding, exemption expiry, and fallback bounds.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import date
from fractions import Fraction
from typing import Any

import pytest

from frostline import tax
from frostline.errors import StateError, ValidationError
from frostline.tax_schema import apply_tax_schema
from helpers import seed_customer


@pytest.fixture()
def tax_conn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_tax_schema(conn)
    seed_customer(conn, "ACME")
    tax.create_jurisdiction(conn, code="CA-ON", name="Ontario, Canada")
    tax.set_profile(conn, customer_code="ACME", jurisdiction_code="CA-ON")
    yield conn


def acme_id(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()
    return int(row["id"])


def shortfall_tax(
    conn: sqlite3.Connection,
    amount: int = 20000,
    *,
    on: date = date(2026, 1, 31),
    fallback: int = 1000,
) -> dict[str, Any]:
    computed = tax.compute_tax(
        conn,
        customer_id=acme_id(conn),
        lines=[{"kind": "shortfall", "amount_cents": amount}],
        on_date=on,
        fallback_bps=fallback,
    )
    assert computed is not None
    return computed["breakdown"][0]


def rule(conn: sqlite3.Connection, kind: str, bps: int, start: str, end: str = "") -> dict:
    return tax.create_rule(
        conn,
        jurisdiction_code="CA-ON",
        charge_kind=kind,
        rate_bps=bps,
        valid_from=start,
        valid_to=end,
    )


def test_shortfall_rule_window_inclusive_both_ends(tax_conn: sqlite3.Connection) -> None:
    rule(tax_conn, "all", 1300, "2026-01-01")
    rule(tax_conn, "shortfall", 500, "2026-02-01", "2026-02-28")
    before = shortfall_tax(tax_conn, on=date(2026, 1, 31))
    assert (before["source"], before["rate_bps"]) == ("all_rule", 1300)
    first_day = shortfall_tax(tax_conn, on=date(2026, 2, 1))
    assert (first_day["source"], first_day["rate_bps"]) == ("rule", 500)
    last_day = shortfall_tax(tax_conn, on=date(2026, 2, 28))
    assert (last_day["source"], last_day["rate_bps"]) == ("rule", 500)
    after = shortfall_tax(tax_conn, on=date(2026, 3, 1))
    assert (after["source"], after["rate_bps"]) == ("all_rule", 1300)


def test_shortfall_adjacent_windows_supersede(tax_conn: sqlite3.Connection) -> None:
    rule(tax_conn, "shortfall", 500, "2026-01-01", "2026-01-31")
    rule(tax_conn, "shortfall", 700, "2026-02-01")
    assert shortfall_tax(tax_conn, on=date(2026, 1, 31))["rate_bps"] == 500
    assert shortfall_tax(tax_conn, on=date(2026, 2, 1))["rate_bps"] == 700
    assert shortfall_tax(tax_conn, on=date(2027, 6, 1))["rate_bps"] == 700


def test_retired_rules_fall_through_chain(tax_conn: sqlite3.Connection) -> None:
    all_rule = rule(tax_conn, "all", 1300, "2026-01-01")
    kind_rule = rule(tax_conn, "shortfall", 500, "2026-01-01")
    assert shortfall_tax(tax_conn)["source"] == "rule"
    tax.retire_rule(tax_conn, int(kind_rule["id"]))
    fallen = shortfall_tax(tax_conn)
    assert (fallen["source"], fallen["rate_bps"]) == ("all_rule", 1300)
    tax.retire_rule(tax_conn, int(all_rule["id"]))
    fallen = shortfall_tax(tax_conn)
    assert (fallen["source"], fallen["rate_bps"]) == ("rate_card", 1000)


def test_exempt_profile_zeroes_shortfall_until_certificate_expiry(
    tax_conn: sqlite3.Connection,
) -> None:
    rule(tax_conn, "shortfall", 500, "2026-01-01")
    tax.set_profile(
        tax_conn,
        customer_code="ACME",
        jurisdiction_code="CA-ON",
        exempt=True,
        exemption_certificate="EX-1",
        exemption_expires_on="2026-01-31",
    )
    entry = shortfall_tax(tax_conn, on=date(2026, 1, 31))  # expiry day itself
    assert entry["source"] == "exempt" and entry["tax_cents"] == 0
    with pytest.raises(StateError, match="expired on 2026-01-31"):
        shortfall_tax(tax_conn, on=date(2026, 2, 1))


def test_shortfall_lines_group_before_rounding(tax_conn: sqlite3.Connection) -> None:
    rule(tax_conn, "shortfall", 5000, "2026-01-01")
    computed = tax.compute_tax(
        tax_conn,
        customer_id=acme_id(tax_conn),
        lines=[
            {"kind": "shortfall", "amount_cents": 1},
            {"kind": "shortfall", "amount_cents": 1},
        ],
        on_date=date(2026, 1, 31),
        fallback_bps=1000,
    )
    assert computed is not None
    # Grouped 2 cents at 50% taxes 1; per-line rounding would tax 2.
    assert len(computed["breakdown"]) == 1
    assert computed["breakdown"][0]["taxable_cents"] == 2
    assert computed["tax_cents"] == 1


@pytest.mark.parametrize(
    ("amount", "expected"),
    [(5, 1), (4, 0), (15, 2), (-5, -1), (-4, 0), (-15, -2), (0, 0)],
)
def test_shortfall_tax_half_up_ties(
    tax_conn: sqlite3.Connection, amount: int, expected: int
) -> None:
    # 1000 bps on 5 cents is exactly half a cent: away from zero.
    entry = shortfall_tax(tax_conn, amount, fallback=1000)
    assert entry["source"] == "rate_card"
    assert entry["tax_cents"] == expected


def test_shortfall_negative_lines_net_within_group(tax_conn: sqlite3.Connection) -> None:
    rule(tax_conn, "shortfall", 1000, "2026-01-01")
    computed = tax.compute_tax(
        tax_conn,
        customer_id=acme_id(tax_conn),
        lines=[
            {"kind": "shortfall", "amount_cents": 10000},
            {"kind": "shortfall", "amount_cents": -10000},
            {"kind": "storage", "amount_cents": 5000},
        ],
        on_date=date(2026, 1, 31),
        fallback_bps=1000,
    )
    assert computed is not None
    by_kind = {entry["charge_kind"]: entry for entry in computed["breakdown"]}
    assert by_kind["shortfall"]["taxable_cents"] == 0
    assert by_kind["shortfall"]["tax_cents"] == 0
    assert computed["tax_cents"] == by_kind["storage"]["tax_cents"] == 500


def test_shortfall_no_profile_or_no_tables_returns_none(
    conn: sqlite3.Connection,
) -> None:
    seed_customer(conn, "ACME")
    lines = [{"kind": "shortfall", "amount_cents": 20000}]
    # No tax tables at all (fresh schema carries them; drop to prove
    # the legacy path still answers None rather than raising).
    for table in (
        "invoice_tax_lines",
        "customer_tax_profiles",
        "tax_rules",
        "tax_jurisdictions",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    assert (
        tax.compute_tax(
            conn,
            customer_id=acme_id(conn),
            lines=lines,
            on_date=date(2026, 1, 31),
            fallback_bps=1000,
        )
        is None
    )
    apply_tax_schema(conn)
    assert (
        tax.compute_tax(
            conn,
            customer_id=acme_id(conn),
            lines=lines,
            on_date=date(2026, 1, 31),
            fallback_bps=1000,
        )
        is None
    )  # tables present, but no profile for this customer


def test_shortfall_fallback_bounds_and_hostile_lines(tax_conn: sqlite3.Connection) -> None:
    assert shortfall_tax(tax_conn, fallback=0)["tax_cents"] == 0
    assert shortfall_tax(tax_conn, fallback=10000)["tax_cents"] == 20000
    for fallback in (-1, 10001, True):
        with pytest.raises(ValidationError):
            shortfall_tax(tax_conn, fallback=fallback)  # type: ignore[arg-type]
    for lines in (
        [{"kind": "shortfall", "amount_cents": True}],
        [{"kind": "shortfall", "amount_cents": "200"}],
        [{"amount_cents": 200}],
        ["shortfall"],
    ):
        with pytest.raises(ValidationError):
            tax.compute_tax(
                tax_conn,
                customer_id=acme_id(tax_conn),
                lines=lines,  # type: ignore[arg-type]
                on_date=date(2026, 1, 31),
                fallback_bps=1000,
            )


def test_seeded_shortfall_tax_model(tax_conn: sqlite3.Connection) -> None:
    rng = random.Random(777)
    rates = {"storage": 1300, "shortfall": 500, "detention": 250}
    rule(tax_conn, "all", 900, "2026-01-01")
    for kind, bps in rates.items():
        rule(tax_conn, kind, bps, "2026-01-01")
    kinds = [*rates, "picking"]  # picking resolves through the all rule
    for _ in range(40):
        lines = [
            {"kind": rng.choice(kinds), "amount_cents": rng.randrange(-5000, 50001)}
            for _ in range(rng.randrange(1, 8))
        ]
        computed = tax.compute_tax(
            tax_conn,
            customer_id=acme_id(tax_conn),
            lines=lines,
            on_date=date(2026, 1, 31),
            fallback_bps=1000,
        )
        assert computed is not None
        grouped: dict[str, int] = {}
        for line in lines:
            grouped[line["kind"]] = grouped.get(line["kind"], 0) + line["amount_cents"]
        expected_total = 0
        for kind, taxable in grouped.items():
            exact = Fraction(taxable * rates.get(kind, 900), 10000)
            rounded = int(exact + Fraction(1, 2)) if exact >= 0 else -int(-exact + Fraction(1, 2))
            expected_total += rounded
        assert computed["tax_cents"] == expected_total
        assert sum(e["tax_cents"] for e in computed["breakdown"]) == expected_total
