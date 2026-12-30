"""Pure demand-model maths for forecasting (split from forecast).

Level/trend fitting, day-of-week factors, and turning those into a
dated forecast series. No database access: the caller supplies the
daily shipped-units series, so the backtest and the live forecast
share exactly the same arithmetic.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from frostline.timeutil import format_date

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _round2(value: float) -> float:
    return round(value + 0.0, 2)


def _moving_average(series: list[int], window: int) -> float:
    tail = series[-window:]
    return _round2(sum(tail) / len(tail)) if tail else 0.0


def _fit_level_trend(series: list[int]) -> tuple[float, float]:
    """Least-squares line; return (level on last day, slope per day)."""
    n = len(series)
    if n == 0:
        return 0.0, 0.0
    mean_x = (n - 1) / 2
    mean_y = sum(series) / n
    denom = sum((x - mean_x) ** 2 for x in range(n))
    slope = sum((x - mean_x) * (y - mean_y) for x, y in enumerate(series)) / denom if denom else 0.0
    level = mean_y + slope * ((n - 1) - mean_x)
    return level, slope


def _dow_factors(series: list[int], start: date) -> list[float]:
    """Multiplicative weekday factors, Monday first."""
    overall = sum(series) / len(series) if series else 0.0
    if overall <= 0:
        return [1.0] * 7
    totals = [0] * 7
    counts = [0] * 7
    for i, units in enumerate(series):
        weekday = (start + timedelta(days=i)).weekday()
        totals[weekday] += units
        counts[weekday] += 1
    return [(totals[d] / counts[d]) / overall if counts[d] else 1.0 for d in range(7)]


def _forecast_days(
    *,
    level: float,
    trend: float,
    factors: list[float],
    as_of: date,
    horizon_days: int,
) -> list[dict[str, Any]]:
    days: list[dict[str, Any]] = []
    for ahead in range(1, horizon_days + 1):
        day = as_of + timedelta(days=ahead)
        units = max(0.0, (level + trend * ahead) * factors[day.weekday()])
        days.append(
            {
                "date": format_date(day),
                "weekday": WEEKDAYS[day.weekday()],
                "units": _round2(units),
            }
        )
    return days
