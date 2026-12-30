"""Demand forecasting from shipped order history (read-only).

Method, deliberately simple and explainable to an operator:

* History is units shipped per UTC day (``orders.shipped_at`` /
  ``order_lines.qty_shipped``) over a trailing window ending on the
  as-of date, zero-filled so quiet days count.
* Level and trend come from an ordinary least-squares line over the
  daily series; the level is the line's value on the last history
  day, so a growing product forecasts from where it is now, not from
  its window average.  7- and 28-day moving averages are reported as
  diagnostics alongside.
* Day-of-week seasonality is a multiplicative factor per weekday:
  mean demand on that weekday divided by the overall mean (1.0 when
  there is no demand to learn from).  A forecast day is
  ``max(0, (level + trend * days_ahead) * dow_factor)``.
* Stock-out cover is simulated FEFO day by day: each forecast day
  consumes from the earliest-expiring usable lots first, and units
  left in a lot the morning after its expiry date are wasted, so
  short-dated stock cannot flatter the cover figure.  Usable stock
  mirrors allocation rules: available lots, unreserved units, no
  quarantine or dock locations, active chambers, not yet expired.

Limitations: no holiday calendar, no price/promotion effects, and the
trend is fitted on the raw series, so strong weekly seasonality
leaks a little into the slope.  The backtest module measures how
much that matters on the warehouse's own history.

Per-product entry construction lives in
:mod:`frostline.forecast_entries` and is re-exported here.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import date
from typing import Any

from frostline.forecast_cover import _simulate_cover
from frostline.forecast_models import _round2
from frostline.timeutil import format_date
from frostline.validation import require_int_range


def demand_forecast(
    conn: sqlite3.Connection,
    *,
    horizon_days: int = 14,
    history_days: int = 84,
    as_of: str | date | None = None,
    customer_code: str | None = None,
    sku: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Forecast shipped demand per product over the next horizon days."""
    horizon = require_int_range(
        horizon_days, field="horizon days", minimum=1, maximum=MAX_HORIZON_DAYS
    )
    day, history, cap, forecasts = _forecast_entries(
        conn,
        horizon_days=horizon,
        cover_days=MAX_HORIZON_DAYS,
        history_days=history_days,
        as_of=as_of,
        customer_code=customer_code,
        sku=sku,
        limit=limit,
    )
    for entry in forecasts:
        entry.pop("_extended")
        entry.pop("_lots")
    forecasts.sort(key=lambda e: (-e["forecast_total_units"], e["customer_code"], e["sku"]))
    forecasts = forecasts[:cap]
    return {
        "as_of": format_date(day),
        "horizon_days": horizon,
        "history_days": history,
        "method": "least-squares level/trend x day-of-week factor, FEFO cover simulation",
        "forecasts": forecasts,
        "summary": {
            "products": len(forecasts),
            "forecast_total_units": _round2(sum(e["forecast_total_units"] for e in forecasts)),
            "high_risk": sum(1 for e in forecasts if e["risk"] == "high"),
            "medium_risk": sum(1 for e in forecasts if e["risk"] == "medium"),
        },
    }


def replenishment_suggestions(
    conn: sqlite3.Connection,
    *,
    target_cover_days: int = 21,
    history_days: int = 84,
    as_of: str | date | None = None,
    customer_code: str | None = None,
    sku: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Units to bring in so forecast demand is covered for target days.

    Suggested quantity is forecast demand over the target window minus
    stock the FEFO simulation can actually consume in that window
    (short-dated units that would expire unused do not count), rounded
    up to whole units.  Products already covered are omitted unless a
    single SKU was named.
    """
    target = require_int_range(
        target_cover_days, field="target cover days", minimum=1, maximum=MAX_HORIZON_DAYS
    )
    day, history, cap, entries = _forecast_entries(
        conn,
        horizon_days=target,
        cover_days=target,
        history_days=history_days,
        as_of=as_of,
        customer_code=customer_code,
        sku=sku,
        limit=limit,
    )
    suggestions: list[dict[str, Any]] = []
    for entry in entries:
        window = _simulate_cover(entry["_lots"], entry["_extended"][:target], as_of=day)
        demand = sum(day_row["units"] for day_row in entry["_extended"][:target])
        # Only stock the simulation actually consumed counts: units
        # that expire unused inside the window meet no demand.
        shortfall = demand - window["consumed_units"]
        suggested = math.ceil(shortfall) if shortfall > 0 else 0
        if suggested == 0 and sku is None:
            continue
        suggestions.append(
            {
                "customer_code": entry["customer_code"],
                "sku": entry["sku"],
                "product_name": entry["product_name"],
                "target_cover_days": target,
                "forecast_demand_units": _round2(demand),
                "available_units": entry["available_units"],
                "expiry_adjusted_units": entry["expiry_adjusted_units"],
                "days_of_cover": entry["days_of_cover"],
                "stockout_date": entry["stockout_date"],
                "risk": entry["risk"],
                "suggested_units": suggested,
            }
        )
    suggestions.sort(key=lambda e: (-e["suggested_units"], e["customer_code"], e["sku"]))
    suggestions = suggestions[:cap]
    return {
        "as_of": format_date(day),
        "target_cover_days": target,
        "history_days": history,
        "suggestions": suggestions,
        "summary": {
            "products": len(suggestions),
            "suggested_units": sum(e["suggested_units"] for e in suggestions),
        },
    }


# Entry construction is implemented in forecast_entries; re-exported
# here so existing importers (including forecast_backtest's private
# imports) keep working unchanged.
from frostline.forecast_entries import (  # noqa: E402
    _WEEKDAYS,
    MAX_HISTORY_DAYS,
    MAX_HORIZON_DAYS,
    _daily_series,
    _forecast_entries,
    _product_forecast,
    _products,
    _resolve_as_of,
)

__all__ = [
    "MAX_HISTORY_DAYS",
    "MAX_HORIZON_DAYS",
    "_WEEKDAYS",
    "_daily_series",
    "_forecast_entries",
    "_product_forecast",
    "_products",
    "_resolve_as_of",
    "demand_forecast",
    "replenishment_suggestions",
]
