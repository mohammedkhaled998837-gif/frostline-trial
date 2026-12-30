"""Per-product forecast entries from shipped order history.

Scope resolution, the zero-filled daily shipped series, and the
per-product entry (level/trend, day-of-week factors, FEFO cover)
live here; :mod:`frostline.forecast` shapes entries into the
demand forecast and replenishment reports and re-exports these
names.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.errors import NotFoundError
from frostline.forecast_cover import _risk, _simulate_cover, _usable_lots
from frostline.forecast_models import (
    WEEKDAYS,
    _dow_factors,
    _fit_level_trend,
    _forecast_days,
    _moving_average,
    _round2,
)
from frostline.timeutil import format_date, parse_date, today_utc
from frostline.validation import capped_limit, require_code, require_int_range

MAX_HORIZON_DAYS = 366
MAX_HISTORY_DAYS = 1096
_WEEKDAYS = WEEKDAYS


def _resolve_as_of(as_of: str | date | None) -> date:
    if as_of is None:
        return today_utc()
    if isinstance(as_of, date):
        return as_of
    return parse_date(as_of, field="as-of date")


def _products(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None,
    sku: str | None,
) -> list[sqlite3.Row]:
    """Products in scope, validating an explicitly named customer/SKU."""
    customer_id: int | None = None
    if customer_code is not None:
        code = require_code(customer_code, field="customer code")
        row = conn.execute("SELECT id FROM customers WHERE code = ?", (code,)).fetchone()
        if row is None:
            raise NotFoundError("customer", code)
        customer_id = int(row["id"])
    sku_code = require_code(sku, field="sku") if sku is not None else None
    rows = conn.execute(
        "SELECT products.id, products.sku, products.name, customers.code AS customer_code "
        "FROM products JOIN customers ON customers.id = products.customer_id "
        "WHERE (? IS NULL OR customers.id = ?) AND (? IS NULL OR products.sku = ?) "
        "ORDER BY customers.code, products.sku",
        (customer_id, customer_id, sku_code, sku_code),
    ).fetchall()
    if sku is not None and not rows:
        raise NotFoundError("product", require_code(sku, field="sku"))
    return list(rows)


def _daily_series(
    conn: sqlite3.Connection,
    product_id: int,
    *,
    start: date,
    end: date,
) -> list[int]:
    """Zero-filled shipped units per day from start to end inclusive."""
    shipped: dict[str, int] = {}
    for row in conn.execute(
        "SELECT substr(orders.shipped_at, 1, 10) AS day, "
        "SUM(order_lines.qty_shipped) AS units "
        "FROM order_lines JOIN orders ON orders.id = order_lines.order_id "
        "WHERE order_lines.product_id = ? AND orders.shipped_at != '' "
        "AND substr(orders.shipped_at, 1, 10) BETWEEN ? AND ? "
        "GROUP BY day",
        (product_id, format_date(start), format_date(end)),
    ):
        shipped[str(row["day"])] = int(row["units"] or 0)
    days = (end - start).days + 1
    return [shipped.get(format_date(start + timedelta(days=i)), 0) for i in range(days)]


def _product_forecast(
    conn: sqlite3.Connection,
    product: sqlite3.Row,
    *,
    as_of: date,
    history_days: int,
    horizon_days: int,
    cover_days: int,
) -> dict[str, Any]:
    start = as_of - timedelta(days=history_days - 1)
    series = _daily_series(conn, int(product["id"]), start=start, end=as_of)
    level, trend = _fit_level_trend(series)
    factors = _dow_factors(series, start)
    sim_days = max(horizon_days, cover_days)
    extended = _forecast_days(
        level=level, trend=trend, factors=factors, as_of=as_of, horizon_days=sim_days
    )
    lots = _usable_lots(conn, int(product["id"]), as_of=as_of)
    cover = _simulate_cover(lots, extended, as_of=as_of)
    window = _simulate_cover(lots, extended[:horizon_days], as_of=as_of)
    # Expiry adjustment is judged over the display horizon; the long
    # simulation only answers when stock runs out.
    cover["expiry_adjusted_units"] = window["expiry_adjusted_units"]
    cover["wasted_units"] = window["wasted_units"]
    cover["consumed_units"] = window["consumed_units"]
    forecast = extended[:horizon_days]
    has_demand = sum(series) > 0
    return {
        "customer_code": str(product["customer_code"]),
        "sku": str(product["sku"]),
        "product_name": str(product["name"]),
        "history_units": sum(series),
        "avg_daily_units": _round2(sum(series) / len(series)) if series else 0.0,
        "ma7_units": _moving_average(series, 7),
        "ma28_units": _moving_average(series, 28),
        "level_units": _round2(max(0.0, level)),
        "trend_units_per_day": round(trend, 4),
        "dow_factors": {_WEEKDAYS[d]: _round2(factors[d]) for d in range(7)},
        "forecast": forecast,
        "forecast_total_units": _round2(sum(day["units"] for day in forecast)),
        **cover,
        "risk": _risk(int(cover["days_of_cover"]), has_demand),
        "_extended": extended,
        "_lots": lots,
    }


def _forecast_entries(
    conn: sqlite3.Connection,
    *,
    horizon_days: int,
    cover_days: int,
    history_days: int,
    as_of: str | date | None,
    customer_code: str | None,
    sku: str | None,
    limit: int,
) -> tuple[date, int, int, list[dict[str, Any]]]:
    """Validated scope plus one forecast entry per in-scope product.

    Products with no shipped history are omitted unless a single SKU
    was named (asking about one product deserves an answer even when
    it never shipped). Entries keep their ``_extended``/``_lots``
    working data; callers strip or consume them.
    """
    history = require_int_range(
        history_days, field="history days", minimum=7, maximum=MAX_HISTORY_DAYS
    )
    cap = capped_limit(limit)
    day = _resolve_as_of(as_of)
    entries: list[dict[str, Any]] = []
    for product in _products(conn, customer_code=customer_code, sku=sku):
        entry = _product_forecast(
            conn,
            product,
            as_of=day,
            history_days=history,
            horizon_days=horizon_days,
            cover_days=cover_days,
        )
        if sku is None and entry["history_units"] == 0:
            continue
        entries.append(entry)
    return day, history, cap, entries
