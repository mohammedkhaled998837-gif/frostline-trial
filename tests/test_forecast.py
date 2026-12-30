"""Forecast tests with seeded shipped history and hand-computed values."""

from __future__ import annotations

import itertools
import sqlite3
from collections.abc import Callable
from datetime import date, timedelta

import pytest

from frostline import forecast, forecast_backtest
from frostline.errors import NotFoundError, ValidationError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)

AS_OF = date(2026, 12, 26)  # Saturday
_refs = itertools.count(1)


def ship(
    conn: sqlite3.Connection,
    customer_id: int,
    product_id: int,
    day: date,
    units: int,
) -> None:
    cursor = conn.execute(
        "INSERT INTO orders (customer_id, reference, status, shipped_at, created_at) "
        "VALUES (?, ?, 'shipped', ?, ?)",
        (
            customer_id,
            f"ORD-{next(_refs):05d}",
            f"{day.isoformat()}T12:00:00Z",
            f"{day}T00:00:00Z",
        ),
    )
    conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, qty_shipped) "
        "VALUES (?, ?, ?, ?, ?)",
        (cursor.lastrowid, product_id, units, units, units),
    )
    conn.commit()


def seed_history(
    conn: sqlite3.Connection,
    customer_id: int,
    product_id: int,
    days: int,
    units_for: Callable[[date, int], int],
    *,
    end: date = AS_OF,
) -> None:
    start = end - timedelta(days=days - 1)
    for i in range(days):
        day = start + timedelta(days=i)
        units = units_for(day, i)
        if units:
            ship(conn, customer_id, product_id, day, units)


def make_product(conn: sqlite3.Connection, sku: str = "SKU-1") -> tuple[int, int]:
    customer_id = seed_customer(conn)
    return customer_id, seed_product(conn, customer_id, sku)


def add_stock(
    conn: sqlite3.Connection,
    product_id: int,
    qty: int,
    *,
    expiry: str = "",
    reserved: int = 0,
    kind: str = "pallet",
    lot_code: str = "LOT-1",
    location_code: str = "A-01-1",
) -> None:
    chamber_id = seed_chamber(conn, f"FZ-{location_code}")
    location_id = seed_location(conn, chamber_id, location_code, kind=kind)
    lot_id = seed_lot(conn, product_id, lot_code, expiry_date=expiry)
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=qty, reserved=reserved)


def test_constant_demand_forecast_is_exact(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, _i: 10)
    report = forecast.demand_forecast(conn, horizon_days=14, history_days=28, as_of=AS_OF)
    (entry,) = report["forecasts"]
    assert entry["history_units"] == 280
    assert entry["avg_daily_units"] == 10.0
    assert entry["ma7_units"] == 10.0
    assert entry["ma28_units"] == 10.0
    assert entry["level_units"] == 10.0
    assert entry["trend_units_per_day"] == 0.0
    assert set(entry["dow_factors"].values()) == {1.0}
    assert [day["units"] for day in entry["forecast"]] == [10.0] * 14
    assert entry["forecast"][0]["date"] == "2026-12-27"
    assert entry["forecast_total_units"] == 140.0
    assert report["summary"]["forecast_total_units"] == 140.0


def test_moving_averages_and_trend(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, i: i + 1)
    (entry,) = forecast.demand_forecast(conn, history_days=28, as_of=AS_OF)["forecasts"]
    # Series 1..28: mean 14.5, last 7 mean 25, slope exactly 1, level 28.
    assert entry["avg_daily_units"] == 14.5
    assert entry["ma7_units"] == 25.0
    assert entry["ma28_units"] == 14.5
    assert entry["trend_units_per_day"] == 1.0
    assert entry["level_units"] == 28.0


def test_day_of_week_factors(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda d, _i: 70 if d.weekday() == 0 else 0)
    (entry,) = forecast.demand_forecast(conn, history_days=28, as_of=AS_OF)["forecasts"]
    assert entry["avg_daily_units"] == 10.0
    assert entry["dow_factors"]["mon"] == 7.0
    assert entry["dow_factors"]["tue"] == 0.0
    non_monday = [d for d in entry["forecast"] if d["weekday"] != "mon"]
    assert all(d["units"] == 0.0 for d in non_monday)
    mondays = [d for d in entry["forecast"] if d["weekday"] == "mon"]
    assert mondays and all(d["units"] > 0 for d in mondays)


def test_cover_and_stockout_date(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, _i: 10)
    add_stock(conn, product_id, 95)
    (entry,) = forecast.demand_forecast(conn, history_days=28, as_of=AS_OF)["forecasts"]
    assert entry["available_units"] == 95
    assert entry["days_of_cover"] == 9
    assert entry["stockout_date"] == "2027-01-05"
    assert entry["risk"] == "medium"


def test_expiry_wastes_short_dated_stock(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, _i: 10)
    add_stock(conn, product_id, 100, expiry="2026-12-28")
    (entry,) = forecast.demand_forecast(conn, history_days=28, as_of=AS_OF)["forecasts"]
    # Usable on 27th and 28th (20 units); the other 80 expire unused.
    assert entry["days_of_cover"] == 2
    assert entry["stockout_date"] == "2026-12-29"
    assert entry["wasted_units"] == 80.0
    assert entry["expiry_adjusted_units"] == 20.0
    assert entry["risk"] == "high"


def test_reserved_and_quarantine_stock_excluded(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, _i: 10)
    add_stock(conn, product_id, 100, reserved=40)
    add_stock(conn, product_id, 500, kind="quarantine", lot_code="LOT-Q", location_code="Q-01")
    (entry,) = forecast.demand_forecast(conn, history_days=28, as_of=AS_OF)["forecasts"]
    assert entry["available_units"] == 60
    assert entry["days_of_cover"] == 6


def test_replenishment_suggestion(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, _i: 10)
    add_stock(conn, product_id, 30)
    report = forecast.replenishment_suggestions(
        conn, target_cover_days=21, history_days=28, as_of=AS_OF
    )
    (entry,) = report["suggestions"]
    assert entry["forecast_demand_units"] == 210.0
    assert entry["suggested_units"] == 180
    assert report["summary"]["suggested_units"] == 180


def test_replenishment_covered_product_omitted_unless_named(
    conn: sqlite3.Connection,
) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, _i: 10)
    add_stock(conn, product_id, 500)
    report = forecast.replenishment_suggestions(
        conn, target_cover_days=21, history_days=28, as_of=AS_OF
    )
    assert report["suggestions"] == []
    named = forecast.replenishment_suggestions(
        conn, target_cover_days=21, history_days=28, as_of=AS_OF, sku="SKU-1"
    )
    assert named["suggestions"][0]["suggested_units"] == 0


def test_zero_history_excluded_unless_named(conn: sqlite3.Connection) -> None:
    make_product(conn)
    assert forecast.demand_forecast(conn, as_of=AS_OF)["forecasts"] == []
    (entry,) = forecast.demand_forecast(conn, as_of=AS_OF, sku="SKU-1")["forecasts"]
    assert entry["history_units"] == 0
    assert entry["forecast_total_units"] == 0.0
    assert entry["risk"] == "none"
    assert entry["stockout_date"] is None


def test_unknown_customer_and_sku(conn: sqlite3.Connection) -> None:
    make_product(conn)
    with pytest.raises(NotFoundError):
        forecast.demand_forecast(conn, as_of=AS_OF, customer_code="NOPE")
    with pytest.raises(NotFoundError):
        forecast.demand_forecast(conn, as_of=AS_OF, sku="NOPE-1")


def test_parameter_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        forecast.demand_forecast(conn, horizon_days=0, as_of=AS_OF)
    with pytest.raises(ValidationError):
        forecast.demand_forecast(conn, history_days=3, as_of=AS_OF)
    with pytest.raises(ValidationError):
        forecast.replenishment_suggestions(conn, target_cover_days=0, as_of=AS_OF)
    with pytest.raises(ValidationError):
        forecast_backtest.forecast_backtest(conn, holdout_days=14, history_days=20, as_of=AS_OF)


def test_backtest_constant_demand_is_perfect(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 42, lambda _d, _i: 10)
    report = forecast_backtest.forecast_backtest(
        conn, holdout_days=14, history_days=42, as_of=AS_OF
    )
    (entry,) = report["products"]
    assert entry["actual_units"] == 140
    assert entry["predicted_units"] == 140.0
    assert entry["model_mae_units"] == 0.0
    assert entry["model_mape_percent"] == 0.0
    assert report["summary"]["model"]["mae_units"] == 0.0
    assert report["summary"]["naive"]["mae_units"] == 0.0


def test_backtest_model_beats_naive_on_weekly_pattern(
    conn: sqlite3.Connection,
) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 56, lambda d, _i: 70 if d.weekday() == 0 else 0)
    report = forecast_backtest.forecast_backtest(
        conn, holdout_days=14, history_days=56, as_of=AS_OF
    )
    (entry,) = report["products"]
    assert entry["actual_units"] == 140
    assert entry["model_mae_units"] < entry["naive_mae_units"]
    assert report["summary"]["model"]["mae_units"] < report["summary"]["naive"]["mae_units"]


def test_backtest_no_demand_mape_is_none(conn: sqlite3.Connection) -> None:
    make_product(conn)
    report = forecast_backtest.forecast_backtest(conn, as_of=AS_OF, sku="SKU-1")
    (entry,) = report["products"]
    assert entry["model_mape_percent"] is None
    assert report["summary"]["model"]["mape_percent"] is None
