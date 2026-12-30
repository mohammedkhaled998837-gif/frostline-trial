"""CLI group: demand forecasting (read-only analytics).

Examples:
    frostline forecast demand --horizon-days 14
    frostline forecast demand --customer ACME --sku SALMON-1
    frostline forecast stockout --horizon-days 30
    frostline forecast replenishment --target-cover-days 21
    frostline forecast backtest --holdout-days 14
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import forecast, forecast_backtest
from frostline.command_common import (
    FORECAST_BACKTEST_FIELDS,
    FORECAST_DEMAND_FIELDS,
    FORECAST_REPLENISHMENT_FIELDS,
    FORECAST_STOCKOUT_FIELDS,
    forecast_rows,
    group,
    leaf,
)
from frostline.render import emit, print_table


def _scope_kwargs(args: argparse.Namespace) -> dict[str, object]:
    """Forecast scope shared by every forecast leaf."""
    return {
        "history_days": args.history_days,
        "as_of": args.as_of,
        "customer_code": args.customer,
        "sku": args.sku,
        "limit": args.limit,
    }


def _demand_report(args: argparse.Namespace) -> dict[str, Any]:
    return forecast.demand_forecast(
        args.conn,
        horizon_days=args.horizon_days,
        **_scope_kwargs(args),  # type: ignore[arg-type]
    )


def _cmd_demand(args: argparse.Namespace) -> int:
    report = _demand_report(args)
    if args.json:
        emit(report, as_json=True)
        return 0
    rows = forecast_rows(report["forecasts"], FORECAST_DEMAND_FIELDS)
    print_table(
        [
            "product",
            "avg/day",
            "ma7",
            "ma28",
            "trend/day",
            f"next {report['horizon_days']}d",
            "available",
            "days cover",
            "stockout",
            "risk",
        ],
        rows,
    )
    summary = report["summary"]
    print(
        f"{summary['products']} products, {summary['forecast_total_units']} units forecast, "
        f"{summary['high_risk']} high risk, {summary['medium_risk']} medium risk"
    )
    return 0


def _cmd_stockout(args: argparse.Namespace) -> int:
    report = _demand_report(args)
    at_risk = [e for e in report["forecasts"] if e["risk"] in ("high", "medium")]
    at_risk.sort(key=lambda e: (e["days_of_cover"], e["customer_code"], e["sku"]))
    payload = {
        "as_of": report["as_of"],
        "horizon_days": report["horizon_days"],
        "history_days": report["history_days"],
        "at_risk": at_risk,
        "summary": {
            "products_at_risk": len(at_risk),
            "high_risk": sum(1 for e in at_risk if e["risk"] == "high"),
            "medium_risk": sum(1 for e in at_risk if e["risk"] == "medium"),
        },
    }
    if args.json:
        emit(payload, as_json=True)
        return 0
    rows = forecast_rows(at_risk, FORECAST_STOCKOUT_FIELDS)
    print_table(
        ["product", "available", "expiry-adj", "avg/day", "days cover", "stockout", "risk"],
        rows,
    )
    print(f"{len(at_risk)} products at stock-out risk within the cover window")
    return 0


def _cmd_replenishment(args: argparse.Namespace) -> int:
    report = forecast.replenishment_suggestions(
        args.conn,
        target_cover_days=args.target_cover_days,
        **_scope_kwargs(args),  # type: ignore[arg-type]
    )
    if args.json:
        emit(report, as_json=True)
        return 0
    rows = forecast_rows(report["suggestions"], FORECAST_REPLENISHMENT_FIELDS)
    print_table(
        ["product", "demand", "available", "days cover", "stockout", "risk", "bring in"],
        rows,
    )
    summary = report["summary"]
    print(
        f"{summary['products']} products short of {report['target_cover_days']} days cover, "
        f"{summary['suggested_units']} units suggested"
    )
    return 0


def _cmd_backtest(args: argparse.Namespace) -> int:
    report = forecast_backtest.forecast_backtest(
        args.conn,
        holdout_days=args.holdout_days,
        **_scope_kwargs(args),  # type: ignore[arg-type]
    )
    if args.json:
        emit(report, as_json=True)
        return 0
    rows = forecast_rows(report["products"], FORECAST_BACKTEST_FIELDS)
    print_table(
        ["product", "actual", "predicted", "model MAE", "model MAPE%", "naive MAE", "naive MAPE%"],
        rows,
    )
    summary = report["summary"]
    print(
        f"over {report['holdout_days']} held-out days: model MAE "
        f"{summary['model']['mae_units']} vs naive {summary['naive']['mae_units']}"
    )
    return 0


def _add_scope(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--customer", help="only this customer code")
    parser.add_argument("--sku", help="only this SKU (with --customer if ambiguous)")
    parser.add_argument("--as-of", help="forecast date YYYY-MM-DD (default: today UTC)")
    parser.add_argument("--limit", type=int, default=100)


def register(subparsers: Any) -> None:
    commands = group(
        subparsers,
        "forecast",
        "demand forecasting: demand, stock-out risk, replenishment, backtest",
    )

    demand = leaf(commands, "demand", "forecast shipped demand per product", _cmd_demand)
    demand.add_argument("--horizon-days", type=int, default=14)
    demand.add_argument("--history-days", type=int, default=84)
    _add_scope(demand)

    stockout = leaf(commands, "stockout", "products at stock-out risk", _cmd_stockout)
    stockout.add_argument("--horizon-days", type=int, default=30)
    stockout.add_argument("--history-days", type=int, default=84)
    _add_scope(stockout)

    replenishment = leaf(
        commands,
        "replenishment",
        "suggested units to reach target days of cover",
        _cmd_replenishment,
    )
    replenishment.add_argument("--target-cover-days", type=int, default=21)
    replenishment.add_argument("--history-days", type=int, default=84)
    _add_scope(replenishment)

    backtest = leaf(commands, "backtest", "score the model on held-out recent days", _cmd_backtest)
    backtest.add_argument("--holdout-days", type=int, default=14)
    backtest.add_argument("--history-days", type=int, default=98)
    _add_scope(backtest)
