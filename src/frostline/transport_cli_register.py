"""CLI registration for the transport group.

Split from :mod:`frostline.commands_transport` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import transport
from frostline.command_common import group, leaf
from frostline.commands_transport import (
    _arrive,
    _cancel,
    _complete,
    _costs,
    _depart,
    _fail,
    _pod,
    _report_cost,
    _report_exceptions,
    _report_on_time,
    _report_temp,
    _route_create,
    _route_list,
    _route_show,
    _stop_add,
    _stop_remove,
    _temp_check,
)


def _add_cost_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--fuel-cents", type=int, help="fuel cost in exact cents")
    parser.add_argument("--tolls-cents", type=int, help="tolls cost in exact cents")
    parser.add_argument("--driver-cents", type=int, help="driver cost in exact cents")


def _add_period_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", help="route date from YYYY-MM-DD")
    parser.add_argument("--until", help="route date to YYYY-MM-DD")


def _register_route(leaves: Any) -> None:
    route = group(leaves, "route", "plan and inspect delivery routes")
    create = leaf(route, "create", "plan a route for one vehicle and driver", _route_create)
    create.add_argument("--date", required=True, help="route date YYYY-MM-DD")
    create.add_argument("--plate", required=True, help="vehicle plate")
    create.add_argument("--driver", required=True, help="driver name")
    create.add_argument("--planned-depart", help="planned departure timestamp (UTC ISO)")
    create.add_argument("--temp-min", help="minimum route temperature in Celsius")
    create.add_argument("--temp-max", help="maximum route temperature in Celsius")
    create.add_argument("--note")
    listing = leaf(route, "list", "list routes", _route_list)
    listing.add_argument("--status", choices=transport.ROUTE_STATUSES)
    _add_period_args(listing)
    show = leaf(route, "show", "show one route with its stops", _route_show)
    show.add_argument("number")


def _register_stops(leaves: Any) -> None:
    stop = group(leaves, "stop", "manage route stops while planned")
    add = leaf(stop, "add", "add an order as a stop", _stop_add)
    add.add_argument("number")
    add.add_argument("order")
    add.add_argument("--sequence", type=int, help="stop sequence (default: next)")
    add.add_argument("--planned-at", help="planned arrival timestamp (UTC ISO)")
    add.add_argument("--note")
    remove = leaf(stop, "remove", "remove a stop from a planned route", _stop_remove)
    remove.add_argument("number")
    remove.add_argument("sequence", type=int)


def _register_run(leaves: Any) -> None:
    depart = leaf(leaves, "depart", "mark a planned route departed", _depart)
    depart.add_argument("number")
    depart.add_argument("--at", help="departure timestamp (UTC ISO, default: now)")
    arrive = leaf(leaves, "arrive", "record arrival at a stop", _arrive)
    arrive.add_argument("number")
    arrive.add_argument("sequence", type=int)
    arrive.add_argument("--at", help="arrival timestamp (UTC ISO, default: now)")
    pod = leaf(leaves, "pod", "record proof of delivery at a stop", _pod)
    pod.add_argument("number")
    pod.add_argument("sequence", type=int)
    pod.add_argument("--received", type=int, required=True, help="units received")
    pod.add_argument("--signature", help="name of the person who signed")
    pod.add_argument("--exception", choices=transport.EXCEPTION_KINDS)
    pod.add_argument("--note", help="exception note")
    pod.add_argument("--at", help="delivery timestamp (UTC ISO, default: now)")
    fail = leaf(leaves, "fail", "fail a stop outright", _fail)
    fail.add_argument("number")
    fail.add_argument("sequence", type=int)
    fail.add_argument("--exception", required=True, choices=transport.EXCEPTION_KINDS)
    fail.add_argument("--note", help="exception note")
    fail.add_argument("--at", help="failure timestamp (UTC ISO, default: now)")
    costs = leaf(leaves, "costs", "record exact route costs in cents", _costs)
    costs.add_argument("number")
    _add_cost_args(costs)
    complete = leaf(leaves, "complete", "complete a route with all stops closed", _complete)
    complete.add_argument("number")
    complete.add_argument("--at", help="completion timestamp (UTC ISO, default: now)")
    _add_cost_args(complete)
    cancel = leaf(leaves, "cancel", "cancel a planned route", _cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason")
    temp = leaf(leaves, "temp-check", "record a manual temperature reading", _temp_check)
    temp.add_argument("number")
    temp.add_argument("--temp", required=True, help="temperature in Celsius, e.g. -21.5")
    temp.add_argument("--at", help="check timestamp (UTC ISO, default: now)")
    temp.add_argument("--note")


def _register_reports(leaves: Any) -> None:
    report = group(leaves, "report", "cost, on-time, exception, and temperature reports")
    cost = leaf(report, "cost", "route costs per stop, order, and unit", _report_cost)
    _add_period_args(cost)
    on_time = leaf(report, "on-time", "arrival punctuality against plan", _report_on_time)
    _add_period_args(on_time)
    on_time.add_argument("--grace-minutes", type=int, default=15)
    exceptions = leaf(report, "exceptions", "delivery exceptions by kind", _report_exceptions)
    _add_period_args(exceptions)
    temp_report = leaf(report, "temp", "temperature checks and excursions", _report_temp)
    temp_report.add_argument("--number", help="limit to one route")
    _add_period_args(temp_report)
