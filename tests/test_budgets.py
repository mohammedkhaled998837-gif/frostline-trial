"""Service tests for cost centres, budgets, actuals, and reports."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import budgets, budgets_reports, sites
from frostline.budgets_schema import apply_budgets_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)


@pytest.fixture()
def bconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_budgets_schema(conn)
    sites.create_site(conn, code="NORTH", name="North depot")
    budgets.create_cost_centre(
        conn, code="HALL-A", name="Chamber hall A", kind="warehouse", site_code="NORTH"
    )
    budgets.create_cost_centre(conn, code="FLEET", name="Transport desk", kind="transport")
    yield conn


def approved_budget(conn: sqlite3.Connection) -> None:
    budgets.create_budget(conn, year=2027)
    # 1,200,000 a year of energy = 100,000 a month exactly.
    budgets.set_annual_line(
        conn, year=2027, cost_centre_code="HALL-A", category="ENERGY", annual_cents=1_200_000
    )
    budgets.set_line(
        conn,
        year=2027,
        cost_centre_code="FLEET",
        category="FUEL",
        month=1,
        amount_cents=50_000,
    )
    budgets.approve_budget(conn, 2027, actor="finance")


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in (
        "budget_revisions",
        "budget_actuals",
        "budget_lines",
        "budgets",
        "cost_centres",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="budget tables are missing"):
        budgets.create_cost_centre(conn, code="HALL-A", name="Hall")
    apply_budgets_schema(conn)
    apply_budgets_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE budget_actuals")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_budgets_schema(conn)


def test_cost_centre_register_and_closure(bconn: sqlite3.Connection) -> None:
    record = budgets.get_cost_centre(bconn, "hall-a")
    assert record["site_code"] == "NORTH"
    assert record["status"] == "active"
    with pytest.raises(ConflictError, match="already exists"):
        budgets.create_cost_centre(bconn, code="HALL-A", name="Again")
    with pytest.raises(NotFoundError):
        budgets.create_cost_centre(bconn, code="X-1", name="Nowhere", site_code="SOUTH")
    closed = budgets.close_cost_centre(bconn, "FLEET")
    assert closed["status"] == "closed"
    assert budgets.close_cost_centre(bconn, "FLEET")["status"] == "closed"  # idempotent
    assert [row["code"] for row in budgets.list_cost_centres(bconn, status="active")] == ["HALL-A"]
    budgets.create_budget(bconn, year=2027)
    with pytest.raises(StateError, match="closed"):
        budgets.set_line(
            bconn,
            year=2027,
            cost_centre_code="FLEET",
            category="FUEL",
            month=1,
            amount_cents=100,
        )
    assert budgets.reopen_cost_centre(bconn, "FLEET")["status"] == "active"


def test_annual_spread_is_exact_to_the_cent(bconn: sqlite3.Connection) -> None:
    budgets.create_budget(bconn, year=2027)
    result = budgets.set_annual_line(
        bconn, year=2027, cost_centre_code="HALL-A", category="ENERGY", annual_cents=100_001
    )
    # 100001 = 12 * 8333 + 5, so the first five months carry a cent more.
    assert result["monthly_cents"] == [8334] * 5 + [8333] * 7
    assert sum(result["monthly_cents"]) == 100_001
    record = budgets.get_budget(bconn, 2027)
    assert record["planned_cents"] == 100_001
    assert record["line_count"] == 12
    # Re-spreading the same figure changes nothing and ledgers nothing.
    again = budgets.set_annual_line(
        bconn, year=2027, cost_centre_code="HALL-A", category="ENERGY", annual_cents=100_001
    )
    assert again["months_changed"] == 0
    assert len(budgets.list_revisions(bconn, 2027)) == 12


def test_approval_workflow_and_revision_ledger(bconn: sqlite3.Connection) -> None:
    budgets.create_budget(bconn, year=2027)
    with pytest.raises(ConflictError, match="already exists"):
        budgets.create_budget(bconn, year=2027)
    with pytest.raises(StateError, match="no lines"):
        budgets.approve_budget(bconn, 2027)
    with pytest.raises(StateError, match="draft"):
        budgets.post_actual(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=1,
            amount_cents=100,
        )
    budgets.set_line(
        bconn,
        year=2027,
        cost_centre_code="HALL-A",
        category="ENERGY",
        month=1,
        amount_cents=100_000,
    )
    approved = budgets.approve_budget(bconn, 2027, actor="finance")
    assert approved["status"] == "approved"
    assert approved["approved_by"] == "finance"
    with pytest.raises(StateError, match="only a draft"):
        budgets.approve_budget(bconn, 2027)
    # Approved changes are revisions and need a reason.
    with pytest.raises(ValidationError, match="revision reason"):
        budgets.set_line(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=1,
            amount_cents=110_000,
        )
    budgets.set_line(
        bconn,
        year=2027,
        cost_centre_code="HALL-A",
        category="ENERGY",
        month=1,
        amount_cents=110_000,
        reason="tariff rise",
        actor="finance",
    )
    revisions = budgets.list_revisions(bconn, 2027)
    assert [row["kind"] for row in revisions] == ["line_set", "approved", "line_set"]
    last = revisions[-1]
    assert last["old_amount_cents"] == 100_000
    assert last["new_amount_cents"] == 110_000
    assert last["reason"] == "tariff rise"
    budgets.remove_line(
        bconn,
        year=2027,
        cost_centre_code="HALL-A",
        category="ENERGY",
        month=1,
        reason="moved to HALL-B",
    )
    assert budgets.list_revisions(bconn, 2027)[-1]["kind"] == "line_removed"
    with pytest.raises(NotFoundError):
        budgets.remove_line(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=1,
            reason="again",
        )
    locked = budgets.lock_budget(bconn, 2027, actor="finance")
    assert locked["status"] == "locked"
    with pytest.raises(StateError, match="locked"):
        budgets.set_line(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=2,
            amount_cents=1,
            reason="too late",
        )
    with pytest.raises(StateError, match="locked"):
        budgets.post_actual(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=2,
            amount_cents=1,
        )


def test_actuals_posting_references_and_credits(bconn: sqlite3.Connection) -> None:
    approved_budget(bconn)
    posted = budgets.post_actual(
        bconn,
        year=2027,
        cost_centre_code="HALL-A",
        category="energy",
        month=1,
        amount_cents=104_250,
        reference="INV-881",
    )
    assert posted["category"] == "ENERGY"
    assert posted["source"] == "manual"
    with pytest.raises(ConflictError, match="already posted"):
        budgets.post_actual(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=1,
            amount_cents=1,
            reference="INV-881",
        )
    with pytest.raises(ValidationError, match="must not be zero"):
        budgets.post_actual(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=1,
            amount_cents=0,
        )
    # A supplier credit is a negative posting, not an edit.
    budgets.post_actual(
        bconn,
        year=2027,
        cost_centre_code="HALL-A",
        category="ENERGY",
        month=1,
        amount_cents=-4_250,
        reference="CR-12",
    )
    rows = budgets.list_actuals(bconn, year=2027, cost_centre_code="HALL-A")
    assert [row["amount_cents"] for row in rows] == [104_250, -4_250]
    assert budgets.get_budget(bconn, 2027)["actual_cents"] == 100_000


def test_import_actuals_skips_duplicates_atomically(bconn: sqlite3.Connection) -> None:
    approved_budget(bconn)
    rows = [
        {
            "centre": "HALL-A",
            "category": "ENERGY",
            "month": 1,
            "amount_cents": 90_000,
            "reference": "INV-1",
        },
        {
            "centre": "HALL-A",
            "category": "ENERGY",
            "month": 2,
            "amount_cents": 95_000,
            "reference": "INV-2",
        },
        {
            "centre": "FLEET",
            "category": "FUEL",
            "month": 1,
            "amount_cents": 40_000,
        },
    ]
    result = budgets.import_actuals(bconn, year=2027, rows=rows)
    assert result == {
        "year": 2027,
        "posted": 3,
        "skipped_duplicates": 0,
        "posted_cents": 225_000,
    }
    # Re-importing the same file posts only the unreferenced row again.
    again = budgets.import_actuals(bconn, year=2027, rows=rows)
    assert again["posted"] == 1
    assert again["skipped_duplicates"] == 2
    # A bad row anywhere rejects the whole file.
    bad = [
        {
            "centre": "HALL-A",
            "category": "ENERGY",
            "month": 3,
            "amount_cents": 1,
            "reference": "INV-3",
        },
        {"centre": "NOPE", "category": "ENERGY", "month": 3, "amount_cents": 1},
    ]
    with pytest.raises(NotFoundError):
        budgets.import_actuals(bconn, year=2027, rows=bad)
    assert budgets.list_actuals(bconn, year=2027, month=3) == []
    with pytest.raises(ValidationError, match="row 1"):
        budgets.import_actuals(
            bconn,
            year=2027,
            rows=[{"centre": "HALL-A", "category": "ENERGY", "month": 13, "amount_cents": 1}],
        )


def test_variance_report_ytd_and_unbudgeted(bconn: sqlite3.Connection) -> None:
    approved_budget(bconn)
    budgets.post_actual(
        bconn,
        year=2027,
        cost_centre_code="HALL-A",
        category="ENERGY",
        month=1,
        amount_cents=110_000,
    )
    budgets.post_actual(
        bconn,
        year=2027,
        cost_centre_code="HALL-A",
        category="ENERGY",
        month=2,
        amount_cents=90_000,
    )
    budgets.post_actual(
        bconn,
        year=2027,
        cost_centre_code="HALL-A",
        category="REPAIRS",
        month=2,
        amount_cents=25_000,
    )
    budgets.post_actual(
        bconn,
        year=2027,
        cost_centre_code="HALL-A",
        category="ENERGY",
        month=9,
        amount_cents=500_000,
    )
    report = budgets_reports.variance_report(bconn, year=2027, through_month=2)
    rows = {(row["cost_centre_code"], row["category"]): row for row in report["rows"]}
    energy = rows[("HALL-A", "ENERGY")]
    assert energy["budget_ytd_cents"] == 200_000
    assert energy["actual_ytd_cents"] == 200_000
    assert energy["variance_cents"] == 0
    assert energy["variance_bp"] == 0
    assert energy["budget_year_cents"] == 1_200_000
    assert energy["actual_year_cents"] == 700_000
    assert energy["remaining_year_cents"] == 500_000
    repairs = rows[("HALL-A", "REPAIRS")]
    assert repairs["budget_ytd_cents"] == 0
    assert repairs["variance_cents"] == -25_000
    assert repairs["variance_bp"] is None
    fuel = rows[("FLEET", "FUEL")]
    assert fuel["variance_cents"] == 50_000
    assert fuel["variance_bp"] == 10_000
    assert report["totals"]["budget_ytd_cents"] == 250_000
    assert report["totals"]["actual_ytd_cents"] == 225_000
    assert report["totals"]["variance_cents"] == 25_000
    assert report["totals"]["variance_bp"] == 1_000
    by_centre = {row["cost_centre_code"]: row for row in report["by_cost_centre"]}
    assert by_centre["HALL-A"]["variance_cents"] == -25_000
    only_fleet = budgets_reports.variance_report(
        bconn, year=2027, through_month=2, cost_centre_code="FLEET"
    )
    assert [row["category"] for row in only_fleet["rows"]] == ["FUEL"]


def test_forecast_run_rate(bconn: sqlite3.Connection) -> None:
    approved_budget(bconn)
    for month, amount in ((1, 110_000), (2, 90_000), (3, 100_000)):
        budgets.post_actual(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=month,
            amount_cents=amount,
        )
    report = budgets_reports.forecast_report(bconn, year=2027, through_month=3)
    rows = {(row["cost_centre_code"], row["category"]): row for row in report["rows"]}
    energy = rows[("HALL-A", "ENERGY")]
    assert energy["actual_ytd_cents"] == 300_000
    assert energy["monthly_run_rate_cents"] == 100_000
    assert energy["forecast_year_cents"] == 1_200_000
    assert energy["forecast_variance_cents"] == 0
    # No fuel spend yet: the run rate forecasts zero, under budget.
    assert rows[("FLEET", "FUEL")]["forecast_year_cents"] == 0
    assert rows[("FLEET", "FUEL")]["forecast_variance_cents"] == 50_000
    # At December the forecast is the actual itself.
    december = budgets_reports.forecast_report(bconn, year=2027, through_month=12)
    dec_rows = {(row["cost_centre_code"], row["category"]): row for row in december["rows"]}
    assert dec_rows[("HALL-A", "ENERGY")]["forecast_year_cents"] == 300_000
    # Half-up rounding: 100 cents over 8 months scales to 150 exactly,
    # and 25 over 8 months (37.5) rounds to 38.
    budgets.post_actual(
        bconn,
        year=2027,
        cost_centre_code="FLEET",
        category="TOLLS",
        month=1,
        amount_cents=25,
    )
    august = budgets_reports.forecast_report(bconn, year=2027, through_month=8)
    aug_rows = {(row["cost_centre_code"], row["category"]): row for row in august["rows"]}
    assert aug_rows[("FLEET", "TOLLS")]["forecast_year_cents"] == 38


def test_hostile_inputs_are_typed(bconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        budgets.create_budget(bconn, year=1999)
    with pytest.raises(ValidationError):
        budgets.create_budget(bconn, year=True)  # type: ignore[arg-type]
    budgets.create_budget(bconn, year=2027)
    with pytest.raises(ValidationError):
        budgets.set_line(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=0,
            amount_cents=1,
        )
    with pytest.raises(ValidationError):
        budgets.set_line(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="ENERGY",
            month=1,
            amount_cents=-1,
        )
    with pytest.raises(ValidationError):
        budgets.set_line(
            bconn,
            year=2027,
            cost_centre_code="HALL-A",
            category="bad category!",
            month=1,
            amount_cents=1,
        )
    with pytest.raises(NotFoundError):
        budgets.get_budget(bconn, 2030)
