"""Deep boundary tests for forecasting and backtest.

These pin exact-threshold behavior: forecast cover/risk step at whole
days, and expiry waste lands the morning after the expiry date.
"""

from __future__ import annotations

import itertools
import random
import sqlite3
from collections.abc import Callable
from datetime import date, timedelta

import pytest

from frostline import forecast, forecast_backtest
from frostline.errors import ValidationError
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
        (customer_id, f"ORD-{next(_refs):05d}", f"{day.isoformat()}T12:00:00Z", f"{day}T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, ?, ?, ?)",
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


def add_stock(conn: sqlite3.Connection, product_id: int, qty: int, *, expiry: str = "") -> None:
    chamber_id = seed_chamber(conn, "FZ-01")
    location_id = seed_location(conn, chamber_id, "A-01-1")
    lot_id = seed_lot(conn, product_id, "LOT-1", expiry_date=expiry)
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=qty)


def only_forecast(conn: sqlite3.Connection, **kwargs: object) -> dict:
    report = forecast.demand_forecast(conn, as_of=AS_OF, sku="SKU-1", **kwargs)  # type: ignore[arg-type]
    (entry,) = report["forecasts"]
    return entry


# -- forecast boundaries -------------------------------------------------------


def test_declining_trend_forecast_clamps_at_zero(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, i: max(0, 54 - 2 * i))
    entry = only_forecast(conn, horizon_days=30, history_days=28)
    units = [day["units"] for day in entry["forecast"]]
    assert all(value >= 0 for value in units)
    assert units[-1] == 0.0
    assert entry["trend_units_per_day"] < 0


def test_single_day_demand_seasonal_spike(conn: sqlite3.Connection) -> None:
    """All demand on the as-of Saturday: other weekdays factor to zero."""
    customer_id, product_id = make_product(conn)
    ship(conn, customer_id, product_id, AS_OF, 70)
    entry = only_forecast(conn, horizon_days=7, history_days=7)
    assert entry["avg_daily_units"] == 10.0
    assert entry["dow_factors"]["sat"] == 7.0
    assert entry["dow_factors"]["sun"] == 0.0
    assert [day["units"] for day in entry["forecast"][:6]] == [0.0] * 6
    # Level 32.5 + trend 7.5/day, seven days out, Saturday factor 7.
    assert entry["forecast"][6]["weekday"] == "sat"
    assert entry["forecast"][6]["units"] == 595.0


def test_monday_only_demand_zeroes_other_weekdays(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda d, _i: 70 if d.weekday() == 0 else 0)
    entry = only_forecast(conn, horizon_days=14, history_days=28)
    assert entry["dow_factors"]["mon"] == 7.0
    for day in entry["forecast"]:
        if day["weekday"] == "mon":
            assert day["units"] > 0
        else:
            assert day["units"] == 0.0


@pytest.mark.parametrize(
    ("stock", "cover", "risk"),
    [
        (69, 6, "high"),
        (70, 7, "high"),  # exactly one week of cover is still high risk
        (71, 7, "high"),  # a part day does not buy a cover day
        (80, 8, "medium"),
        (140, 14, "medium"),
        (150, 15, "low"),
    ],
)
def test_cover_and_risk_day_boundaries(
    conn: sqlite3.Connection, stock: int, cover: int, risk: str
) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, _i: 10)
    add_stock(conn, product_id, stock)
    entry = only_forecast(conn, horizon_days=14, history_days=28)
    assert entry["days_of_cover"] == cover
    assert entry["risk"] == risk
    expected_stockout = (AS_OF + timedelta(days=cover + 1)).isoformat()
    assert entry["stockout_date"] == expected_stockout


def test_lot_expiring_tomorrow_wastes_morning_after(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, _i: 10)
    add_stock(conn, product_id, 100, expiry=(AS_OF + timedelta(days=1)).isoformat())
    entry = only_forecast(conn, horizon_days=14, history_days=28)
    # Day 1 consumes 10; the remaining 90 waste before day 2 demand.
    assert entry["days_of_cover"] == 1
    assert entry["wasted_units"] == 90.0
    assert entry["expiry_adjusted_units"] == 10.0
    assert entry["stockout_date"] == (AS_OF + timedelta(days=2)).isoformat()


def test_lot_expiring_on_as_of_is_unusable_tomorrow(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, _i: 10)
    add_stock(conn, product_id, 100, expiry=AS_OF.isoformat())
    entry = only_forecast(conn, horizon_days=14, history_days=28)
    assert entry["available_units"] == 100
    assert entry["days_of_cover"] == 0
    assert entry["wasted_units"] == 100.0
    assert entry["stockout_date"] == (AS_OF + timedelta(days=1)).isoformat()


def test_replenishment_rounds_fractional_shortfall_up(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 28, lambda _d, i: 20 if i == 27 else 10)
    report = forecast.replenishment_suggestions(
        conn, target_cover_days=1, history_days=28, as_of=AS_OF, sku="SKU-1"
    )
    (suggestion,) = report["suggestions"]
    assert suggestion["forecast_demand_units"] == 11.03
    assert suggestion["suggested_units"] == 12


def test_forecast_parameter_maxima(conn: sqlite3.Connection) -> None:
    make_product(conn)
    entry = only_forecast(conn, horizon_days=366, history_days=1096, limit=1000)
    assert len(entry["forecast"]) == 366
    with pytest.raises(ValidationError):
        forecast.demand_forecast(conn, horizon_days=367, as_of=AS_OF)
    with pytest.raises(ValidationError):
        forecast.demand_forecast(conn, history_days=1097, as_of=AS_OF)
    with pytest.raises(ValidationError):
        forecast.demand_forecast(conn, limit=1001, as_of=AS_OF)
    with pytest.raises(ValidationError):
        forecast.demand_forecast(conn, limit=0, as_of=AS_OF)


def test_history_window_start_inclusive_day_before_excluded(
    conn: sqlite3.Connection,
) -> None:
    customer_id, product_id = make_product(conn)
    ship(conn, customer_id, product_id, AS_OF - timedelta(days=7), 700)
    ship(conn, customer_id, product_id, AS_OF - timedelta(days=6), 70)
    entry = only_forecast(conn, horizon_days=7, history_days=7)
    assert entry["history_units"] == 70


def test_unshipped_orders_do_not_feed_forecast(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    cursor = conn.execute(
        "INSERT INTO orders (customer_id, reference, status, shipped_at, created_at) "
        "VALUES (?, 'ORD-OPEN', 'confirmed', '', '2026-12-26T00:00:00Z')",
        (customer_id,),
    )
    conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, 500, 0, 0)",
        (cursor.lastrowid, product_id),
    )
    conn.commit()
    entry = only_forecast(conn, horizon_days=7, history_days=7)
    assert entry["history_units"] == 0
    assert entry["risk"] == "none"


def test_forecast_never_negative_seeded_series(conn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    customer_id, product_id = make_product(conn)
    seed_history(conn, customer_id, product_id, 84, lambda _d, _i: rng.randint(0, 40))
    entry = only_forecast(conn, horizon_days=60, history_days=84)
    units = [day["units"] for day in entry["forecast"]]
    assert all(value >= 0 for value in units)
    assert entry["forecast_total_units"] == pytest.approx(sum(units), abs=0.01)


def test_limit_keeps_highest_forecast_first(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn)
    for sku, daily in (("SKU-A", 5), ("SKU-B", 20), ("SKU-C", 10)):
        product_id = seed_product(conn, customer_id, sku)
        seed_history(conn, customer_id, product_id, 28, lambda _d, _i, d=daily: d)
    report = forecast.demand_forecast(conn, as_of=AS_OF, history_days=28, limit=2)
    assert [e["sku"] for e in report["forecasts"]] == ["SKU-B", "SKU-C"]
    assert report["summary"]["products"] == 2


# -- backtest boundaries --------------------------------------------------------


def test_backtest_zero_actual_positive_train_mape_none(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)
    # 28 training days at 10/day, then a silent 14-day holdout.
    seed_history(conn, customer_id, product_id, 42, lambda _d, i: 10 if i < 28 else 0)
    report = forecast_backtest.forecast_backtest(
        conn, holdout_days=14, history_days=42, as_of=AS_OF
    )
    (entry,) = report["products"]
    assert entry["actual_units"] == 0
    assert entry["predicted_units"] == 140.0
    assert entry["model_mae_units"] == 10.0
    assert entry["model_mape_percent"] is None
    assert entry["naive_mape_percent"] is None


def test_backtest_mape_excludes_zero_actual_days(conn: sqlite3.Connection) -> None:
    customer_id, product_id = make_product(conn)

    def units(_day: date, i: int) -> int:
        if i < 28:
            return 10
        return 20 if i < 35 else 0  # half the holdout silent

    seed_history(conn, customer_id, product_id, 42, units)
    report = forecast_backtest.forecast_backtest(
        conn, holdout_days=14, history_days=42, as_of=AS_OF
    )
    (entry,) = report["products"]
    assert entry["model_mae_units"] == 10.0
    # MAPE over the seven 20-unit days only: |10-20|/20 = 50%.
    assert entry["model_mape_percent"] == 50.0


def test_backtest_window_boundaries(conn: sqlite3.Connection) -> None:
    make_product(conn)
    report = forecast_backtest.forecast_backtest(
        conn, holdout_days=14, history_days=28, as_of=AS_OF, sku="SKU-1"
    )
    assert report["train_days"] == 14
    with pytest.raises(ValidationError):
        forecast_backtest.forecast_backtest(
            conn, holdout_days=14, history_days=27, as_of=AS_OF, sku="SKU-1"
        )
    wide = forecast_backtest.forecast_backtest(
        conn, holdout_days=92, history_days=106, as_of=AS_OF, sku="SKU-1"
    )
    assert wide["holdout_days"] == 92
    with pytest.raises(ValidationError):
        forecast_backtest.forecast_backtest(
            conn, holdout_days=93, history_days=200, as_of=AS_OF, sku="SKU-1"
        )
