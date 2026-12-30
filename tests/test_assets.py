"""Service tests for the fixed-asset register and depreciation."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import assets, assets_reports, sites
from frostline.assets_schema import apply_assets_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)


@pytest.fixture()
def aconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_assets_schema(conn)
    sites.create_site(conn, code="NORTH", name="North depot")
    sites.create_site(conn, code="SOUTH", name="South depot")
    yield conn


def compressor(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "code": "COMP-01",
        "name": "Blast freezer compressor",
        "category": "refrigeration",
        "acquired_on": "2024-01-15",
        "cost_cents": 120000,
        "salvage_cents": 12000,
        "useful_life_months": 12,
        "site_code": "NORTH",
        "equipment_code": "COMP-01",
    }
    defaults.update(kwargs)
    return assets.register_asset(conn, **defaults)  # type: ignore[arg-type]


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("asset_revaluations", "fixed_assets"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="asset tables are missing"):
        compressor(conn)
    apply_assets_schema(conn)
    apply_assets_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE asset_revaluations")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_assets_schema(conn)


def test_straight_line_schedule_exact_cents(aconn: sqlite3.Connection) -> None:
    compressor(aconn)
    schedule = assets_reports.depreciation_schedule(aconn, "COMP-01")
    rows = schedule["rows"]
    assert [r["period"] for r in rows] == [f"2024-{m:02d}" for m in range(1, 13)]
    # (120000 - 12000) / 12 = 9000 a month, landing on salvage.
    assert [r["charge_cents"] for r in rows] == [9000] * 12
    assert schedule["total_charge_cents"] == 108000
    assert schedule["final_book_value_cents"] == 12000
    record = assets.get_asset(aconn, "comp-01", as_of="2024-06-30")
    assert record["accumulated_cents"] == 54000
    assert record["book_value_cents"] == 66000
    assert record["site_code"] == "NORTH"
    assert record["fully_depreciated"] is False
    done = assets.get_asset(aconn, "COMP-01", as_of="2025-03-01")
    assert done["book_value_cents"] == 12000
    assert done["fully_depreciated"] is True


def test_straight_line_rounding_sums_exactly(aconn: sqlite3.Connection) -> None:
    compressor(
        aconn,
        code="RACK-01",
        category="building",
        cost_cents=100001,
        salvage_cents=1,
        useful_life_months=3,
        site_code=None,
        equipment_code=None,
    )
    rows = assets_reports.depreciation_schedule(aconn, "RACK-01")["rows"]
    assert [r["charge_cents"] for r in rows] == [33333, 33334, 33333]
    assert sum(r["charge_cents"] for r in rows) == 100000
    assert rows[-1]["book_value_cents"] == 1


def test_declining_balance_default_and_explicit_rate(aconn: sqlite3.Connection) -> None:
    compressor(
        aconn,
        code="FORK-02",
        category="handling",
        acquired_on="2024-02-01",
        cost_cents=100000,
        salvage_cents=10000,
        useful_life_months=12,
        method="declining_balance",
        site_code=None,
        equipment_code=None,
    )
    record = assets.get_asset(aconn, "FORK-02")
    # Double-declining over 12 months would be 20000 bp, capped at 10000.
    assert record["declining_rate_bp"] == 10000
    rows = assets_reports.depreciation_schedule(aconn, "FORK-02")["rows"]
    # 100% annual rate: monthly charge is book / 12, final month plugs.
    assert rows[0]["charge_cents"] == 8333
    assert rows[-1]["book_value_cents"] == 10000
    assert sum(r["charge_cents"] for r in rows) == 90000
    compressor(
        aconn,
        code="FORK-03",
        category="handling",
        acquired_on="2024-02-01",
        cost_cents=120000,
        salvage_cents=0,
        useful_life_months=60,
        method="declining_balance",
        declining_rate_bp=1200,
        site_code=None,
        equipment_code=None,
    )
    rows = assets_reports.depreciation_schedule(aconn, "FORK-03")["rows"]
    assert rows[0]["charge_cents"] == 1200  # 120000 * 12% / 12
    assert rows[1]["charge_cents"] == 1188
    assert rows[-1]["book_value_cents"] == 0


def test_register_validation(aconn: sqlite3.Connection) -> None:
    compressor(aconn)
    with pytest.raises(ConflictError, match="already exists"):
        compressor(aconn)
    with pytest.raises(ValidationError, match="category"):
        compressor(aconn, code="X-1", category="spaceships")
    with pytest.raises(ValidationError, match="salvage"):
        compressor(aconn, code="X-2", salvage_cents=120000)
    with pytest.raises(ValidationError, match="useful life"):
        compressor(aconn, code="X-3", useful_life_months=0)
    with pytest.raises(ValidationError, match="future"):
        compressor(aconn, code="X-4", acquired_on="2999-01-01")
    with pytest.raises(ValidationError, match="declining rate"):
        compressor(aconn, code="X-5", declining_rate_bp=500)
    with pytest.raises(NotFoundError):
        compressor(aconn, code="X-6", site_code="NOWHERE")
    with pytest.raises(ValidationError, match="cost cents"):
        compressor(aconn, code="X-7", cost_cents=True)


def test_revaluation_restates_and_resegments(aconn: sqlite3.Connection) -> None:
    compressor(aconn)
    # After 6 months book is 66000; restate to 96000 from July.
    record = assets.revalue_asset(
        aconn,
        "COMP-01",
        revalued_on="2024-07-01",
        new_book_cents=96000,
        reason="Insurance valuation",
    )
    revaluation = record["revaluations"][0]
    assert revaluation["previous_book_cents"] == 66000
    assert revaluation["delta_cents"] == 30000
    rows = assets_reports.depreciation_schedule(aconn, "COMP-01")["rows"]
    # Remaining 6 months spread (96000 - 12000) / 6 = 14000.
    assert [r["charge_cents"] for r in rows[6:]] == [14000] * 6
    assert rows[6]["revaluation_delta_cents"] == 30000
    assert rows[-1]["book_value_cents"] == 12000
    with pytest.raises(ConflictError, match="already has a revaluation"):
        assets.revalue_asset(
            aconn,
            "COMP-01",
            revalued_on="2024-07-20",
            new_book_cents=90000,
            reason="Again",
        )
    with pytest.raises(ValidationError, match="below salvage"):
        assets.revalue_asset(
            aconn,
            "COMP-01",
            revalued_on="2024-09-01",
            new_book_cents=100,
            reason="Too low",
        )


def test_revalue_fully_depreciated_needs_remaining_life(aconn: sqlite3.Connection) -> None:
    compressor(aconn)
    with pytest.raises(StateError, match="fully depreciated"):
        assets.revalue_asset(
            aconn,
            "COMP-01",
            revalued_on="2025-02-01",
            new_book_cents=60000,
            reason="Still running",
        )
    assets.revalue_asset(
        aconn,
        "COMP-01",
        revalued_on="2025-02-01",
        new_book_cents=60000,
        reason="Still running",
        remaining_life_months=6,
    )
    rows = assets_reports.depreciation_schedule(aconn, "COMP-01")["rows"]
    # January 2025 is a zero-charge gap month before the restart.
    assert rows[12]["period"] == "2025-01"
    assert rows[12]["charge_cents"] == 0
    assert [r["charge_cents"] for r in rows[13:]] == [8000] * 6
    assert rows[-1]["book_value_cents"] == 12000


def test_disposal_gain_loss_and_terminal(aconn: sqlite3.Connection) -> None:
    compressor(aconn)
    # Disposed in July: charges Jan-Jun only, book 66000, gain 4000.
    record = assets.dispose_asset(
        aconn,
        "COMP-01",
        disposed_on="2024-07-20",
        kind="sale",
        proceeds_cents=70000,
        note="Sold to neighbouring depot",
    )
    assert record["status"] == "disposed"
    assert record["gain_loss_cents"] == 4000
    assert record["book_value_cents"] == 66000
    rows = assets_reports.depreciation_schedule(aconn, "COMP-01")["rows"]
    assert [r["period"] for r in rows] == [f"2024-{m:02d}" for m in range(1, 7)]
    with pytest.raises(StateError, match="already disposed"):
        assets.dispose_asset(aconn, "COMP-01", disposed_on="2024-08-01", kind="scrap")
    with pytest.raises(StateError, match="cannot be transferred"):
        assets.transfer_asset(aconn, "COMP-01", site_code="SOUTH")
    with pytest.raises(StateError, match="cannot be revalued"):
        assets.revalue_asset(
            aconn,
            "COMP-01",
            revalued_on="2024-08-01",
            new_book_cents=1000,
            reason="Nope",
        )


def test_disposal_loss_and_before_acquisition(aconn: sqlite3.Connection) -> None:
    compressor(aconn)
    with pytest.raises(ValidationError, match="before the acquisition"):
        assets.dispose_asset(aconn, "COMP-01", disposed_on="2023-12-31", kind="scrap")
    record = assets.dispose_asset(aconn, "COMP-01", disposed_on="2024-03-10", kind="write_off")
    # Book after Jan-Feb charges: 120000 - 18000 = 102000, all lost.
    assert record["gain_loss_cents"] == -102000
    assert record["proceeds_cents"] == 0


def test_transfer_and_list_filters(aconn: sqlite3.Connection) -> None:
    compressor(aconn)
    compressor(
        aconn,
        code="VAN-01",
        category="vehicles",
        site_code="SOUTH",
        equipment_code=None,
    )
    moved = assets.transfer_asset(aconn, "COMP-01", site_code="SOUTH")
    assert moved["site_code"] == "SOUTH"
    cleared = assets.transfer_asset(aconn, "COMP-01", clear_site=True)
    assert cleared["site_code"] is None
    with pytest.raises(ValidationError, match="either"):
        assets.transfer_asset(aconn, "COMP-01", site_code="NORTH", clear_site=True)
    assert [r["code"] for r in assets.list_assets(aconn, site_code="SOUTH")] == ["VAN-01"]
    assert [r["code"] for r in assets.list_assets(aconn, category="vehicles")] == ["VAN-01"]
    assert len(assets.list_assets(aconn, status="active")) == 2


def test_book_value_report_as_of(aconn: sqlite3.Connection) -> None:
    compressor(aconn)
    compressor(
        aconn,
        code="VAN-01",
        category="vehicles",
        acquired_on="2024-07-01",
        cost_cents=60000,
        salvage_cents=0,
        useful_life_months=6,
        site_code="SOUTH",
        equipment_code=None,
    )
    assets.dispose_asset(
        aconn, "VAN-01", disposed_on="2024-10-15", kind="sale", proceeds_cents=40000
    )
    report = assets_reports.book_value_report(aconn, as_of="2024-06-30")
    # The van was not acquired yet in June.
    assert [r["asset_code"] for r in report["rows"]] == ["COMP-01"]
    assert report["totals"]["book_value_cents"] == 66000
    report = assets_reports.book_value_report(aconn, as_of="2024-09-30")
    by_code = {r["asset_code"]: r for r in report["rows"]}
    assert by_code["VAN-01"]["status_at_as_of"] == "active"  # sold in October
    assert by_code["VAN-01"]["book_value_cents"] == 30000
    report = assets_reports.book_value_report(aconn, as_of="2024-12-31")
    assert [r["asset_code"] for r in report["rows"]] == ["COMP-01"]
    report = assets_reports.book_value_report(aconn, as_of="2024-12-31", include_disposed=True)
    by_code = {r["asset_code"]: r for r in report["rows"]}
    assert by_code["VAN-01"]["status_at_as_of"] == "disposed"
    assert by_code["VAN-01"]["book_value_cents"] == 30000
    categories = {c["category"]: c for c in report["by_category"]}
    assert categories["refrigeration"]["book_value_cents"] == 12000
    assert report["totals"]["asset_count"] == 2


def test_depreciation_journal(aconn: sqlite3.Connection) -> None:
    compressor(aconn)
    assets.revalue_asset(
        aconn,
        "COMP-01",
        revalued_on="2024-07-01",
        new_book_cents=96000,
        reason="Insurance valuation",
    )
    journal = assets_reports.depreciation_journal(aconn, period_from="2024-06", period_to="2024-08")
    rows = journal["rows"]
    assert [(r["period"], r["kind"], r["amount_cents"]) for r in rows] == [
        ("2024-06", "depreciation", 9000),
        ("2024-07", "depreciation", 14000),
        ("2024-07", "revaluation", 30000),
        ("2024-08", "depreciation", 14000),
    ]
    assert journal["total_depreciation_cents"] == 37000
    assert journal["total_revaluation_delta_cents"] == 30000
    revaluation_row = rows[2]
    assert revaluation_row["debit_account"] == "Fixed assets"
    assert revaluation_row["credit_account"] == "Revaluation reserve"
    with pytest.raises(ValidationError, match="before period from"):
        assets_reports.depreciation_journal(aconn, period_from="2024-08", period_to="2024-06")
    with pytest.raises(ValidationError, match="YYYY-MM"):
        assets_reports.depreciation_journal(aconn, period_from="2024-13", period_to="2025-01")
