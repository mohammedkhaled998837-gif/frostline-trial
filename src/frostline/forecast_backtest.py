"""Forecast accuracy backtest: hold out recent days, score the model.

For each product the trailing ``history_days`` window is split into a
training part and a held-out tail of ``holdout_days``.  The forecast
model (least-squares level/trend x day-of-week factor, see
:mod:`frostline.forecast`) is fitted on the training part only and
scored against the actual shipped units in the tail, next to a naive
baseline that predicts the training daily mean every day.  Errors are
mean absolute error (units/day) and MAPE (percent, over days with
actual demand; ``None`` when the tail had none).  Aggregates weight
every product-day equally, so a high-volume product cannot hide
behind a quiet one.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.forecast import MAX_HISTORY_DAYS, _daily_series, _products, _resolve_as_of
from frostline.forecast_models import _dow_factors, _fit_level_trend, _forecast_days, _round2
from frostline.timeutil import format_date
from frostline.validation import capped_limit, require_int_range


def _score(predicted: list[float], actual: list[int]) -> dict[str, Any]:
    errors = [abs(p - a) for p, a in zip(predicted, actual, strict=True)]
    mape_days = [(abs(p - a) / a) for p, a in zip(predicted, actual, strict=True) if a > 0]
    return {
        "mae_units": _round2(sum(errors) / len(errors)) if errors else 0.0,
        "mape_percent": _round2(100 * sum(mape_days) / len(mape_days)) if mape_days else None,
        "_abs_error": sum(errors),
        "_ape": sum(mape_days),
        "_ape_days": len(mape_days),
        "_days": len(errors),
    }


def forecast_backtest(
    conn: sqlite3.Connection,
    *,
    holdout_days: int = 14,
    history_days: int = 98,
    as_of: str | date | None = None,
    customer_code: str | None = None,
    sku: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Score the forecast model against a naive mean on held-out days."""
    holdout = require_int_range(holdout_days, field="holdout days", minimum=1, maximum=92)
    history = require_int_range(
        history_days, field="history days", minimum=holdout + 14, maximum=MAX_HISTORY_DAYS
    )
    cap = capped_limit(limit)
    day = _resolve_as_of(as_of)
    start = day - timedelta(days=history - 1)
    train_days = history - holdout
    train_end = start + timedelta(days=train_days - 1)

    products: list[dict[str, Any]] = []
    totals = {
        "model": {"_abs_error": 0.0, "_ape": 0.0, "_ape_days": 0, "_days": 0},
        "naive": {"_abs_error": 0.0, "_ape": 0.0, "_ape_days": 0, "_days": 0},
    }
    for product in _products(conn, customer_code=customer_code, sku=sku):
        series = _daily_series(conn, int(product["id"]), start=start, end=day)
        if sku is None and sum(series) == 0:
            continue
        train, actual = series[:train_days], series[train_days:]
        level, trend = _fit_level_trend(train)
        factors = _dow_factors(train, start)
        predicted = [
            float(row["units"])
            for row in _forecast_days(
                level=level,
                trend=trend,
                factors=factors,
                as_of=train_end,
                horizon_days=holdout,
            )
        ]
        naive_mean = sum(train) / len(train) if train else 0.0
        model = _score(predicted, actual)
        naive = _score([naive_mean] * holdout, actual)
        for name, scored in (("model", model), ("naive", naive)):
            for key in totals[name]:
                totals[name][key] += scored[key]
        products.append(
            {
                "customer_code": str(product["customer_code"]),
                "sku": str(product["sku"]),
                "product_name": str(product["name"]),
                "train_units": sum(train),
                "actual_units": sum(actual),
                "predicted_units": _round2(sum(predicted)),
                "model_mae_units": model["mae_units"],
                "model_mape_percent": model["mape_percent"],
                "naive_mae_units": naive["mae_units"],
                "naive_mape_percent": naive["mape_percent"],
            }
        )
    products.sort(key=lambda e: (-e["actual_units"], e["customer_code"], e["sku"]))
    total_products = len(products)
    products = products[:cap]

    def aggregate(name: str) -> dict[str, Any]:
        bucket = totals[name]
        return {
            "mae_units": _round2(bucket["_abs_error"] / bucket["_days"])
            if bucket["_days"]
            else 0.0,
            "mape_percent": _round2(100 * bucket["_ape"] / bucket["_ape_days"])
            if bucket["_ape_days"]
            else None,
        }

    return {
        "as_of": format_date(day),
        "history_days": history,
        "holdout_days": holdout,
        "train_days": train_days,
        "method": "model fitted on training days only; naive = training daily mean",
        "products": products,
        "summary": {
            "products": total_products,
            "model": aggregate("model"),
            "naive": aggregate("naive"),
        },
    }
