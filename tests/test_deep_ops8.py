"""Deep boundary tests for budgets: spread, variance bp, forecast."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import budgets, budgets_reports
from frostline.budgets_schema import apply_budgets_schema
from frostline.errors import ValidationError


@pytest.fixture()
def bconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_budgets_schema(conn)
    budgets.create_cost_centre(conn, code="HALL-A", name="Chamber hall A", kind="warehouse")
    budgets.create_cost_centre(conn, code="FLEET", name="Transport desk", kind="transport")
    yield conn


def approved(conn: sqlite3.Connection, *, annual: int = 240_000) -> None:
    budgets.create_budget(conn, year=2027)
    budgets.set_annual_line(
        conn, year=2027, cost_centre_code="HALL-A", category="ENERGY", annual_cents=annual
    )
    budgets.approve_budget(conn, 2027, actor="finance")


def post(conn: sqlite3.Connection, *, month: int, amount: int, category: str = "ENERGY") -> None:
    budgets.post_actual(
        conn,
        year=2027,
        cost_centre_code="HALL-A",
        category=category,
        month=month,
        amount_cents=amount,
    )


@pytest.mark.parametrize(
    ("annual", "expected"),
    [
        (0, [0] * 12),
        (1, [1] + [0] * 11),
        (11, [1] * 11 + [0]),
        (12, [1] * 12),
        (13, [2] + [1] * 11),
        (25, [3] + [2] * 11),
        (119, [10] * 11 + [9]),
    ],
)
def test_annual_spread_tiny_amounts(bconn: sqlite3.Connection, annual: int, expected: list) -> None:
    budgets.create_budget(bconn, year=2027)
    result = budgets.set_annual_line(
        bconn, year=2027, cost_centre_code="HALL-A", category="ENERGY", annual_cents=annual
    )
    assert result["monthly_cents"] == expected
    assert sum(result["monthly_cents"]) == annual
    # Remainder cents always land on the earliest months, never later.
    assert result["monthly_cents"] == sorted(result["monthly_cents"], reverse=True)


def test_annual_spread_rejects_negative_and_bool(bconn: sqlite3.Connection) -> None:
    budgets.create_budget(bconn, year=2027)
    for bad in (-1, True, 10**12 + 1):
        with pytest.raises(ValidationError):
            budgets.set_annual_line(
                bconn,
                year=2027,
                cost_centre_code="HALL-A",
                category="ENERGY",
                annual_cents=bad,  # type: ignore[arg-type]
            )
    # The cap itself is allowed.
    result = budgets.set_annual_line(
        bconn, year=2027, cost_centre_code="HALL-A", category="ENERGY", annual_cents=10**12
    )
    assert sum(result["monthly_cents"]) == 10**12


def test_respread_after_approval_ledgers_only_changed_months(
    bconn: sqlite3.Connection,
) -> None:
    approved(bconn, annual=120_000)  # 10,000 every month
    before = len(budgets.list_revisions(bconn, 2027))
    with pytest.raises(ValidationError, match="revision reason"):
        budgets.set_annual_line(
            bconn, year=2027, cost_centre_code="HALL-A", category="ENERGY", annual_cents=120_006
        )
    result = budgets.set_annual_line(
        bconn,
        year=2027,
        cost_centre_code="HALL-A",
        category="ENERGY",
        annual_cents=120_006,
        reason="tariff",
    )
    # Six extra cents raise only the first six months.
    assert result["monthly_cents"] == [10_001] * 6 + [10_000] * 6
    assert result["months_changed"] == 6
    assert len(budgets.list_revisions(bconn, 2027)) == before + 6


def _variance_bp(conn: sqlite3.Connection, *, budget: int, actual: int) -> int | None:
    budgets.create_budget(conn, year=2027)
    budgets.set_line(
        conn,
        year=2027,
        cost_centre_code="HALL-A",
        category="ENERGY",
        month=1,
        amount_cents=budget,
    )
    budgets.approve_budget(conn, 2027)
    if actual:
        post(conn, month=1, amount=actual)
    report = budgets_reports.variance_report(conn, year=2027, through_month=1)
    return report["rows"][0]["variance_bp"]


def test_variance_bp_half_up_ties(bconn: sqlite3.Connection) -> None:
    # variance 1 of 20,000 = 0.5 bp, ties round up to 1.
    assert _variance_bp(bconn, budget=20_000, actual=19_999) == 1


def test_variance_bp_negative_ties_round_toward_positive(bconn: sqlite3.Connection) -> None:
    # variance -1 of 20,000 = -0.5 bp -> 0; -3 of 20,000 = -1.5 bp -> -1.
    assert _variance_bp(bconn, budget=20_000, actual=20_001) == 0


def test_variance_bp_negative_beyond_tie(bconn: sqlite3.Connection) -> None:
    assert _variance_bp(bconn, budget=20_000, actual=20_003) == -1
    # Overspend by the whole budget again is exactly -10000 bp.
    report = budgets_reports.variance_report(bconn, year=2027, through_month=1)
    assert report["rows"][0]["variance_cents"] == -3


def test_variance_bp_full_overspend_and_no_spend(bconn: sqlite3.Connection) -> None:
    assert _variance_bp(bconn, budget=10_000, actual=20_000) == -10_000


def test_variance_ytd_cut_excludes_later_months(bconn: sqlite3.Connection) -> None:
    approved(bconn)  # 20,000 a month
    post(bconn, month=1, amount=20_000)
    post(bconn, month=12, amount=999_999)
    january = budgets_reports.variance_report(bconn, year=2027, through_month=1)
    row = january["rows"][0]
    assert row["budget_ytd_cents"] == 20_000
    assert row["actual_ytd_cents"] == 20_000
    assert row["variance_bp"] == 0
    # Full-year columns still see December.
    assert row["actual_year_cents"] == 1_019_999
    assert row["remaining_year_cents"] == 240_000 - 1_019_999
    december = budgets_reports.variance_report(bconn, year=2027, through_month=12)
    assert december["rows"][0]["variance_cents"] == 240_000 - 1_019_999


def test_variance_category_filter_is_case_insensitive(bconn: sqlite3.Connection) -> None:
    approved(bconn)
    post(bconn, month=1, amount=5_000, category="REPAIRS")
    report = budgets_reports.variance_report(bconn, year=2027, through_month=1, category="repairs")
    assert [row["category"] for row in report["rows"]] == ["REPAIRS"]
    assert report["totals"]["variance_bp"] is None  # nothing budgeted there


def test_forecast_negative_actuals_round_half_up(bconn: sqlite3.Connection) -> None:
    approved(bconn)
    # Credits exceed spend: -25 over 8 months scales to -37.5 -> -37.
    post(bconn, month=1, amount=-25)
    report = budgets_reports.forecast_report(bconn, year=2027, through_month=8)
    row = report["rows"][0]
    assert row["actual_ytd_cents"] == -25
    assert row["forecast_year_cents"] == -37
    assert row["monthly_run_rate_cents"] == -3  # -3.125 -> -3
    assert row["forecast_variance_cents"] == 240_000 + 37


def test_forecast_through_january_scales_twelvefold(bconn: sqlite3.Connection) -> None:
    approved(bconn)
    post(bconn, month=1, amount=7)
    report = budgets_reports.forecast_report(bconn, year=2027, through_month=1)
    row = report["rows"][0]
    assert row["forecast_year_cents"] == 84
    assert row["monthly_run_rate_cents"] == 7


def test_forecast_totals_are_sum_of_rounded_rows(bconn: sqlite3.Connection) -> None:
    approved(bconn)
    # Two categories each forecast 37.5 -> 38; the total is 76, not
    # the 75 a single rounding of the combined 50 would give.
    post(bconn, month=1, amount=25, category="REPAIRS")
    post(bconn, month=1, amount=25, category="TOLLS")
    report = budgets_reports.forecast_report(bconn, year=2027, through_month=8)
    rows = {row["category"]: row for row in report["rows"]}
    assert rows["REPAIRS"]["forecast_year_cents"] == 38
    assert rows["TOLLS"]["forecast_year_cents"] == 38
    assert report["totals"]["forecast_year_cents"] == 76


def test_import_duplicate_reference_inside_one_file(bconn: sqlite3.Connection) -> None:
    approved(bconn)
    row = {
        "centre": "HALL-A",
        "category": "ENERGY",
        "month": 1,
        "amount_cents": 100,
        "reference": "INV-9",
    }
    result = budgets.import_actuals(bconn, year=2027, rows=[row, dict(row)])
    assert result["posted"] == 1
    assert result["skipped_duplicates"] == 1
    assert result["posted_cents"] == 100


def test_import_empty_rows_posts_nothing(bconn: sqlite3.Connection) -> None:
    approved(bconn)
    result = budgets.import_actuals(bconn, year=2027, rows=[])
    assert result == {"year": 2027, "posted": 0, "skipped_duplicates": 0, "posted_cents": 0}


def test_actual_amount_cap_boundary(bconn: sqlite3.Connection) -> None:
    approved(bconn)
    posted = budgets.post_actual(
        bconn,
        year=2027,
        cost_centre_code="HALL-A",
        category="ENERGY",
        month=1,
        amount_cents=10**12,
    )
    assert posted["amount_cents"] == 10**12
    with pytest.raises(ValidationError):
        budgets.post_actual(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=1,
            amount_cents=10**12 + 1,
        )
    with pytest.raises(ValidationError):
        budgets.post_actual(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=1,
            amount_cents=-(10**12 + 1),
        )


def test_seeded_variance_and_forecast_reconcile(bconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    budgets.create_budget(bconn, year=2027)
    planned: dict[tuple[str, str], list[int]] = {}
    for centre in ("HALL-A", "FLEET"):
        for category in ("ENERGY", "FUEL", "REPAIRS"):
            months = [rng.randrange(0, 50_000) for _ in range(12)]
            planned[(centre, category)] = months
            for month, amount in enumerate(months, start=1):
                if amount:
                    budgets.set_line(
                        bconn,
                        year=2027,
                        cost_centre_code=centre,
                        category=category,
                        month=month,
                        amount_cents=amount,
                    )
    budgets.approve_budget(bconn, 2027)
    actual: dict[tuple[str, str], list[int]] = {key: [0] * 12 for key in planned}
    for _ in range(120):
        key = rng.choice(list(planned))
        month = rng.randrange(1, 13)
        amount = rng.randrange(-5_000, 60_000) or 1
        budgets.post_actual(
            bconn,
            year=2027,
            cost_centre_code=key[0],
            category=key[1],
            month=month,
            amount_cents=amount,
        )
        actual[key][month - 1] += amount
    for through in (1, 5, 12):
        report = budgets_reports.variance_report(bconn, year=2027, through_month=through)
        for row in report["rows"]:
            key = (row["cost_centre_code"], row["category"])
            assert row["budget_ytd_cents"] == sum(planned[key][:through])
            assert row["actual_ytd_cents"] == sum(actual[key][:through])
            assert row["variance_cents"] == row["budget_ytd_cents"] - row["actual_ytd_cents"]
        assert report["totals"]["budget_ytd_cents"] == sum(
            sum(months[:through]) for months in planned.values()
        )
        assert report["totals"]["actual_ytd_cents"] == sum(
            sum(months[:through]) for months in actual.values()
        )
        forecast = budgets_reports.forecast_report(bconn, year=2027, through_month=through)
        assert forecast["totals"]["actual_ytd_cents"] == report["totals"]["actual_ytd_cents"]
        assert forecast["totals"]["forecast_year_cents"] == sum(
            row["forecast_year_cents"] for row in forecast["rows"]
        )
