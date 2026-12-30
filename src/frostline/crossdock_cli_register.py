"""CLI registration for the crossdock group leaves.

Split from :mod:`frostline.commands_crossdock` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline import crossdock_reports
from frostline.command_common import group, leaf
from frostline.commands_crossdock import (
    _allocate,
    _cancel,
    _dispatch,
    _divert,
    _exception,
    _lane_add,
    _lane_list,
    _lane_show,
    _lane_status,
    _list,
    _plan,
    _report_board,
    _report_dwell,
    _report_exceptions,
    _report_throughput,
    _resolve,
    _show,
    _stage,
)


def _register_lanes(leaves: Any) -> None:
    lane = group(leaves, "lane", "staging lanes (dock locations with a dwell SLA)")
    lane_add = leaf(lane, "add", "register a dock location as a lane", _lane_add)
    lane_add.add_argument("location")
    lane_add.add_argument("--sla-minutes", type=int, default=240, help="dwell SLA in minutes")
    lane_add.add_argument("--note", default="")
    lane_list = leaf(lane, "list", "list lanes with staging load", _lane_list)
    lane_list.add_argument("--status", choices=crossdock_reports.LANE_STATUSES)
    lane_show = leaf(lane, "show", "show one lane", _lane_show)
    lane_show.add_argument("location")
    lane_status = leaf(lane, "status", "set lane active/maintenance/retired", _lane_status)
    lane_status.add_argument("location")
    lane_status.add_argument("status", choices=crossdock_reports.LANE_STATUSES)


def _register_flows(leaves: Any) -> None:
    plan = leaf(leaves, "plan", "flag a receipt line for cross-dock", _plan)
    plan.add_argument("receipt")
    plan.add_argument("line_id", type=int)
    plan.add_argument("lane")
    plan.add_argument("--order", help="target outbound order reference")
    plan.add_argument("--expected-qty", type=int, help="units planned (default: line expected)")
    plan.add_argument("--note", default="")

    stage = leaf(leaves, "stage", "unload units into the staging lane", _stage)
    stage.add_argument("number")
    stage.add_argument("--qty", type=int, default=0)
    stage.add_argument("--damaged-qty", type=int, default=0)
    stage.add_argument("--quarantine", help="quarantine location for damaged units")
    stage.add_argument("--damage-reason", default="")
    stage.add_argument("--allow-over", action="store_true", help="accept over-receipt")
    stage.add_argument("--allow-expired", action="store_true", help="accept expired lot")
    stage.add_argument("--at", help="staging time, UTC ISO (default now)")

    allocate = leaf(leaves, "allocate", "reserve staged units for an order", _allocate)
    allocate.add_argument("number")
    allocate.add_argument("--order", help="order reference (default: flow target)")
    allocate.add_argument("--qty", type=int, help="units (default: as many as the line is short)")
    allocate.add_argument(
        "--override-credit", action="store_true", help="confirm a draft over its credit limit"
    )

    dispatch = leaf(leaves, "dispatch", "pick allocated units out of the lane", _dispatch)
    dispatch.add_argument("number")
    dispatch.add_argument("--qty", type=int, help="units (default: all reserved)")
    dispatch.add_argument("--at", help="dispatch time, UTC ISO (default now)")

    divert = leaf(leaves, "divert", "move unallocated units into storage", _divert)
    divert.add_argument("number")
    divert.add_argument("location")
    divert.add_argument("--qty", type=int, help="units (default: all unallocated)")

    exception = leaf(leaves, "exception", "put a flow on exception hold", _exception)
    exception.add_argument("number")
    exception.add_argument("kind", choices=crossdock_reports.EXCEPTION_KINDS)
    exception.add_argument("--note", required=True)

    resolve = leaf(leaves, "resolve", "clear an exception hold", _resolve)
    resolve.add_argument("number")
    resolve.add_argument("--note", default="")

    cancel = leaf(leaves, "cancel", "cancel an unstaged planned flow", _cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason", default="")

    listing = leaf(leaves, "list", "list flows", _list)
    listing.add_argument("--status", choices=crossdock_reports.FLOW_STATUSES)
    listing.add_argument("--lane")
    listing.add_argument("--order")
    listing.add_argument("--limit", type=int, default=100)
    listing.add_argument("--offset", type=int, default=0)

    show = leaf(leaves, "show", "show one flow with allocations", _show)
    show.add_argument("number")


def _register_reports(leaves: Any) -> None:
    report = group(leaves, "report", "lane board, dwell, exceptions, throughput")
    board = leaf(report, "board", "per-lane load and SLA breaches", _report_board)
    board.add_argument("--as-of", help="judge dwell at this UTC ISO time")
    dwell = leaf(report, "dwell", "open flows by dwell, breaching first", _report_dwell)
    dwell.add_argument("--as-of", help="judge dwell at this UTC ISO time")
    leaf(report, "exceptions", "open exception flows by kind", _report_exceptions)
    throughput = leaf(
        report, "throughput", "staged/dispatched units and SLA compliance", _report_throughput
    )
    throughput.add_argument("--since", required=True, help="window start date")
    throughput.add_argument("--until", required=True, help="window end date")
