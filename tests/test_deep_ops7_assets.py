"""Deep boundary tests for depreciation rounding, revaluation, disposal."""

from __future__ import annotations

import itertools
import random
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import assets, assets_reports, sites
from frostline.assets_schema import apply_assets_schema
from frostline.errors import ConflictError, StateError, ValidationError


@pytest.fixture()
def aconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_assets_schema(conn)
    sites.create_site(conn, code="NORTH", name="North depot")
    yield conn


def register(conn: sqlite3.Connection, code: str, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "code": code,
        "name": f"Asset {code}",
        "category": "refrigeration",
        "acquired_on": "2024-01-15",
        "cost_cents": 120000,
        "salvage_cents": 12000,
        "useful_life_months": 12,
    }
    defaults.update(kwargs)
    return assets.register_asset(conn, **defaults)  # type: ignore[arg-type]


def charges(conn: sqlite3.Connection, code: str) -> list[int]:
    rows = assets_reports.depreciation_schedule(conn, code)["rows"]
    return [int(r["charge_cents"]) for r in rows]


def test_straight_line_one_month_and_single_cent(aconn: sqlite3.Connection) -> None:
    register(aconn, "ONE", cost_cents=5000, salvage_cents=4999, useful_life_months=1)
    assert charges(aconn, "ONE") == [1]
    # One depreciable cent over a year lands in the month cumulative
    # half-up rounding first reaches it (month 6), never twice.
    register(aconn, "CENT", cost_cents=1000, salvage_cents=999, useful_life_months=12)
    rows = assets_reports.depreciation_schedule(aconn, "CENT")["rows"]
    assert [int(r["charge_cents"]) for r in rows] == [0] * 5 + [1] + [0] * 6
    assert rows[-1]["book_value_cents"] == 999


def test_straight_line_half_up_ties(aconn: sqlite3.Connection) -> None:
    # 5 over 2 months: cumulative 2.5 rounds up to 3, then 2.
    register(aconn, "TIE5", cost_cents=105, salvage_cents=100, useful_life_months=2)
    assert charges(aconn, "TIE5") == [3, 2]
    # 1 over 2 months: the half cent rounds up in month one.
    register(aconn, "TIE1", cost_cents=101, salvage_cents=100, useful_life_months=2)
    assert charges(aconn, "TIE1") == [1, 0]
    # 3 over 2 months: 1.5 rounds to 2, then 1.
    register(aconn, "TIE3", cost_cents=103, salvage_cents=100, useful_life_months=2)
    assert charges(aconn, "TIE3") == [2, 1]


def test_declining_balance_reaching_salvage_early_ends(aconn: sqlite3.Connection) -> None:
    # 100% annual rate: month one charges straight down to salvage.
    # The schedule must still end at the segment end, not run on.
    register(
        aconn,
        "FAST",
        cost_cents=120000,
        salvage_cents=110000,
        useful_life_months=60,
        method="declining_balance",
        declining_rate_bp=10000,
    )
    rows = assets_reports.depreciation_schedule(aconn, "FAST")["rows"]
    assert len(rows) == 60
    assert int(rows[0]["charge_cents"]) == 10000
    assert [int(r["charge_cents"]) for r in rows[1:]] == [0] * 59
    assert rows[-1]["period"] == "2028-12"
    assert rows[-1]["book_value_cents"] == 110000
    record = assets.get_asset(aconn, "FAST", as_of="2026-06-30")
    assert record["book_value_cents"] == 110000
    assert record["fully_depreciated"] is True


def test_revalue_down_to_salvage_ends_schedule(aconn: sqlite3.Connection) -> None:
    register(aconn, "DOWN", cost_cents=120000, salvage_cents=12000, useful_life_months=12)
    assets.revalue_asset(
        aconn,
        "DOWN",
        revalued_on="2024-03-01",
        new_book_cents=12000,
        reason="Impaired to scrap value",
        remaining_life_months=6,
    )
    rows = assets_reports.depreciation_schedule(aconn, "DOWN")["rows"]
    # Jan-Feb charges, then six zero-charge months at salvage.
    assert [str(r["period"]) for r in rows] == [f"2024-{m:02d}" for m in range(1, 9)]
    assert [int(r["charge_cents"]) for r in rows] == [9000, 9000] + [0] * 6
    assert int(rows[2]["revaluation_delta_cents"]) == 12000 - 102000
    assert rows[-1]["book_value_cents"] == 12000


def test_declining_balance_tiny_rate_final_plug(aconn: sqlite3.Connection) -> None:
    # 1 bp on 1000 cents rounds to a zero monthly charge; the final
    # segment month plugs the whole depreciable amount.
    register(
        aconn,
        "SLOW",
        cost_cents=1000,
        salvage_cents=0,
        useful_life_months=12,
        method="declining_balance",
        declining_rate_bp=1,
    )
    assert charges(aconn, "SLOW") == [0] * 11 + [1000]


def test_revaluation_in_acquisition_month(aconn: sqlite3.Connection) -> None:
    register(aconn, "SAME", cost_cents=120000, salvage_cents=12000, useful_life_months=12)
    record = assets.revalue_asset(
        aconn,
        "SAME",
        revalued_on="2024-01-20",
        new_book_cents=240000,
        reason="Capitalised installation",
    )
    revaluation = record["revaluations"][0]  # type: ignore[index]
    assert revaluation["previous_book_cents"] == 120000
    assert revaluation["delta_cents"] == 120000
    rows = assets_reports.depreciation_schedule(aconn, "SAME")["rows"]
    # The restated book depreciates over the full twelve months.
    assert [int(r["charge_cents"]) for r in rows] == [19000] * 12
    assert int(rows[0]["revaluation_delta_cents"]) == 120000
    with pytest.raises(ValidationError, match="before the acquisition"):
        assets.revalue_asset(
            aconn,
            "SAME",
            revalued_on="2023-12-01",
            new_book_cents=100000,
            reason="Too early",
        )


def test_revaluations_must_be_in_month_order(aconn: sqlite3.Connection) -> None:
    register(aconn, "ORDER", cost_cents=120000, salvage_cents=0, useful_life_months=24)
    assets.revalue_asset(
        aconn, "ORDER", revalued_on="2024-07-01", new_book_cents=100000, reason="July"
    )
    with pytest.raises(ConflictError, match="month order"):
        assets.revalue_asset(
            aconn, "ORDER", revalued_on="2024-06-01", new_book_cents=90000, reason="June"
        )
    # The next month onward is fine, and the chain reconciles.
    assets.revalue_asset(
        aconn, "ORDER", revalued_on="2024-08-01", new_book_cents=80000, reason="August"
    )
    rows = assets_reports.depreciation_schedule(aconn, "ORDER")["rows"]
    assert rows[-1]["book_value_cents"] == 0
    journal = assets_reports.depreciation_journal(aconn, period_from="2024-01", period_to="2025-12")
    # Cost + revaluation deltas - depreciation = final book (salvage 0).
    assert (
        120000
        + int(journal["total_revaluation_delta_cents"])
        - int(journal["total_depreciation_cents"])
        == 0
    )


def test_disposal_in_acquisition_month(aconn: sqlite3.Connection) -> None:
    register(aconn, "FLIP", cost_cents=120000, salvage_cents=12000, useful_life_months=12)
    record = assets.dispose_asset(
        aconn, "FLIP", disposed_on="2024-01-31", kind="sale", proceeds_cents=125000
    )
    # The disposal month carries no charge, so book is still cost.
    assert record["book_value_cents"] == 120000
    assert record["gain_loss_cents"] == 5000
    assert assets_reports.depreciation_schedule(aconn, "FLIP")["rows"] == []


def test_disposal_after_fully_depreciated(aconn: sqlite3.Connection) -> None:
    register(aconn, "OLD", cost_cents=120000, salvage_cents=12000, useful_life_months=12)
    record = assets.dispose_asset(
        aconn, "OLD", disposed_on="2026-03-01", kind="scrap", proceeds_cents=15000
    )
    assert record["book_value_cents"] == 12000
    assert record["gain_loss_cents"] == 3000
    assert record["accumulated_cents"] == 108000


def test_disposal_same_month_as_revaluation(aconn: sqlite3.Connection) -> None:
    register(aconn, "BOTH", cost_cents=120000, salvage_cents=12000, useful_life_months=12)
    assets.revalue_asset(
        aconn, "BOTH", revalued_on="2024-07-01", new_book_cents=96000, reason="Valuation"
    )
    record = assets.dispose_asset(
        aconn, "BOTH", disposed_on="2024-07-20", kind="sale", proceeds_cents=90000
    )
    # Gain/loss is judged against the restated book, no July charge.
    assert record["book_value_cents"] == 96000
    assert record["gain_loss_cents"] == -6000
    rows = assets_reports.depreciation_schedule(aconn, "BOTH")["rows"]
    assert [str(r["period"]) for r in rows] == [f"2024-{m:02d}" for m in range(1, 7)]


def test_book_value_as_of_acquisition_edges(aconn: sqlite3.Connection) -> None:
    register(aconn, "EDGE", cost_cents=120000, salvage_cents=12000, useful_life_months=12)
    before = assets.get_asset(aconn, "EDGE", as_of="2024-01-14")
    assert before["accumulated_cents"] == 0
    assert before["book_value_cents"] == 120000
    # Full-month convention: the acquisition month's charge counts
    # from the acquisition date itself.
    on_day = assets.get_asset(aconn, "EDGE", as_of="2024-01-15")
    assert on_day["accumulated_cents"] == 9000
    assert on_day["book_value_cents"] == 111000
    report = assets_reports.book_value_report(aconn, as_of="2024-01-14")
    assert report["rows"] == []
    report = assets_reports.book_value_report(aconn, as_of="2024-01-15")
    assert [r["asset_code"] for r in report["rows"]] == ["EDGE"]


def test_journal_month_cap_and_zero_charge_exclusion(aconn: sqlite3.Connection) -> None:
    register(aconn, "CENT", cost_cents=1000, salvage_cents=999, useful_life_months=12)
    journal = assets_reports.depreciation_journal(aconn, period_from="2024-01", period_to="2033-12")
    # 120 inclusive months is allowed; only the one non-zero charge posts.
    assert [(r["period"], r["amount_cents"]) for r in journal["rows"]] == [("2024-06", 1)]
    with pytest.raises(ValidationError, match="longer than 120"):
        assets_reports.depreciation_journal(aconn, period_from="2024-01", period_to="2034-01")


def test_journal_downward_revaluation_accounts(aconn: sqlite3.Connection) -> None:
    register(aconn, "IMPAIR", cost_cents=120000, salvage_cents=12000, useful_life_months=12)
    assets.revalue_asset(
        aconn, "IMPAIR", revalued_on="2024-07-01", new_book_cents=36000, reason="Damage"
    )
    journal = assets_reports.depreciation_journal(aconn, period_from="2024-07", period_to="2024-07")
    rows = {(r["kind"]): r for r in journal["rows"]}
    assert rows["revaluation"]["debit_account"] == "Revaluation reserve"
    assert rows["revaluation"]["credit_account"] == "Fixed assets"
    assert rows["revaluation"]["amount_cents"] == 30000
    assert journal["total_revaluation_delta_cents"] == -30000
    # July charge spreads (36000 - 12000) over the remaining 6 months.
    assert rows["depreciation"]["amount_cents"] == 4000


def test_register_numeric_bounds(aconn: sqlite3.Connection) -> None:
    register(
        aconn,
        "MAX",
        cost_cents=10**12,
        salvage_cents=0,
        useful_life_months=600,
        method="declining_balance",
        declining_rate_bp=10000,
    )
    register(
        aconn,
        "MIN",
        cost_cents=1,
        salvage_cents=0,
        useful_life_months=1,
        method="declining_balance",
        declining_rate_bp=1,
    )
    # A straight-line rate of exactly zero is tolerated as "no rate".
    record = register(aconn, "ZERO", declining_rate_bp=0)
    assert record["declining_rate_bp"] == 0
    for code, kwargs in [
        ("X1", {"cost_cents": 10**12 + 1}),
        ("X2", {"cost_cents": 0}),
        ("X3", {"useful_life_months": 601}),
        ("X4", {"method": "declining_balance", "declining_rate_bp": 0}),
        ("X5", {"method": "declining_balance", "declining_rate_bp": 10001}),
        ("X6", {"salvage_cents": -1}),
        ("X7", {"useful_life_months": True}),
    ]:
        with pytest.raises(ValidationError):
            register(aconn, code, **kwargs)


def test_revalue_remaining_life_resegments(aconn: sqlite3.Connection) -> None:
    register(aconn, "SEG", cost_cents=120000, salvage_cents=0, useful_life_months=12)
    # Shorten: after 6 months book 60000 restated over 3 months.
    assets.revalue_asset(
        aconn,
        "SEG",
        revalued_on="2024-07-01",
        new_book_cents=60000,
        reason="Shorter life",
        remaining_life_months=3,
    )
    rows = assets_reports.depreciation_schedule(aconn, "SEG")["rows"]
    assert [int(r["charge_cents"]) for r in rows] == [10000] * 6 + [20000] * 3
    assert rows[-1]["period"] == "2024-09"
    with pytest.raises(StateError, match="fully depreciated"):
        assets.revalue_asset(
            aconn,
            "SEG",
            revalued_on="2024-10-01",
            new_book_cents=5000,
            reason="Restart without life",
        )


def test_seeded_schedule_invariants(aconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    for index in range(12):
        cost = rng.randrange(1000, 5_000_000)
        salvage = rng.randrange(0, cost)
        life = rng.randrange(1, 121)
        method = rng.choice(["straight_line", "declining_balance"])
        kwargs: dict[str, object] = {
            "cost_cents": cost,
            "salvage_cents": salvage,
            "useful_life_months": life,
            "method": method,
        }
        if method == "declining_balance" and rng.random() < 0.5:
            kwargs["declining_rate_bp"] = rng.randrange(1, 10001)
        code = f"SEED-{index:02d}"
        register(aconn, code, **kwargs)
        schedule = assets_reports.depreciation_schedule(aconn, code)
        rows = schedule["rows"]
        assert len(rows) == life
        assert sum(int(r["charge_cents"]) for r in rows) == cost - salvage
        assert rows[-1]["book_value_cents"] == salvage
        books = [int(r["book_value_cents"]) for r in rows]
        assert all(later <= earlier for earlier, later in itertools.pairwise(books))
        assert all(book >= salvage for book in books)
        accumulated = [int(r["accumulated_cents"]) for r in rows]
        assert accumulated[-1] == cost - salvage
        journal = assets_reports.depreciation_journal(
            aconn, period_from="2024-01", period_to="2033-12"
        )
        own = [int(r["amount_cents"]) for r in journal["rows"] if r["asset_code"] == code]
        assert sum(own) == cost - salvage
    report = assets_reports.book_value_report(aconn, as_of="2035-01-01")
    assert report["totals"]["asset_count"] == 12
    assert report["totals"]["book_value_cents"] == sum(
        int(c["book_value_cents"]) for c in report["by_category"]
    )
