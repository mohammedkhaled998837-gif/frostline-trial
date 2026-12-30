"""CLI group: crossdock (lanes, flows, allocation, dispatch, reports).

Examples:
    frostline crossdock lane add XD-LANE-1 --sla-minutes 180
    frostline crossdock plan RCV-1 3 XD-LANE-1 --order ORD-1
    frostline crossdock stage XD-2026-0001 --qty 40
    frostline crossdock allocate XD-2026-0001
    frostline crossdock dispatch XD-2026-0001
    frostline crossdock divert XD-2026-0001 FZ-A01 --qty 5
    frostline crossdock report board
    frostline crossdock report throughput --since 2026-12-01 --until 2026-12-31

A lane is a dock-kind location registered for cross-dock staging
with a dwell SLA. Flows flag receipt lines to bypass storage;
allocation reserves staging stock explicitly, and dispatch picks it
through the ordinary order path.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import crossdock
from frostline.command_common import emit_document, emit_result, emit_rows, group

LANE_COLUMNS = [
    "location_code",
    "chamber_code",
    "status",
    "dwell_sla_minutes",
    "open_flows",
    "staged_units",
    "capacity_units",
    "utilization_bp",
]


def _lane_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        crossdock.create_lane(
            args.conn,
            location_code=args.location,
            dwell_sla_minutes=args.sla_minutes,
            note=args.note,
            actor=args.actor,
        ),
    )


def _lane_list(args: argparse.Namespace) -> int:
    return emit_rows(args, crossdock.list_lanes(args.conn, status=args.status), LANE_COLUMNS)


def _lane_show(args: argparse.Namespace) -> int:
    return emit_result(args, crossdock.get_lane(args.conn, args.location))


def _lane_status(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        crossdock.set_lane_status(
            args.conn, location_code=args.location, status=args.status, actor=args.actor
        ),
    )


def _plan(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        crossdock.plan_flow(
            args.conn,
            receipt_reference=args.receipt,
            line_id=args.line_id,
            lane_code=args.lane,
            order_reference=args.order,
            expected_qty=args.expected_qty,
            note=args.note,
            actor=args.actor,
        ),
    )


def _stage(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        crossdock.stage_flow(
            args.conn,
            number=args.number,
            qty=args.qty,
            damaged_qty=args.damaged_qty,
            quarantine_location_code=args.quarantine,
            damage_reason=args.damage_reason,
            allow_over=args.allow_over,
            allow_expired=args.allow_expired,
            at=args.at,
            actor=args.actor,
        ),
    )


def _allocate(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        crossdock.allocate_flow(
            args.conn,
            number=args.number,
            order_reference=args.order,
            qty=args.qty,
            override_credit=args.override_credit,
            actor=args.actor,
        ),
    )


def _dispatch(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        crossdock.dispatch_flow(
            args.conn, number=args.number, qty=args.qty, at=args.at, actor=args.actor
        ),
    )


def _divert(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        crossdock.divert_flow(
            args.conn,
            number=args.number,
            location_code=args.location,
            qty=args.qty,
            actor=args.actor,
        ),
    )


def _exception(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        crossdock.report_exception(
            args.conn, number=args.number, kind=args.kind, note=args.note, actor=args.actor
        ),
    )


def _resolve(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        crossdock.resolve_exception(
            args.conn, number=args.number, note=args.note, actor=args.actor
        ),
    )


def _cancel(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        crossdock.cancel_flow(args.conn, number=args.number, reason=args.reason, actor=args.actor),
    )


def _list(args: argparse.Namespace) -> int:
    rows = crossdock.list_flows(
        args.conn,
        status=args.status,
        lane_code=args.lane,
        order_reference=args.order,
        limit=args.limit,
        offset=args.offset,
    )
    return emit_rows(args, rows, FLOW_COLUMNS)


def _show(args: argparse.Namespace) -> int:
    return emit_document(
        args,
        crossdock.get_flow(args.conn, args.number),
        exclude=("allocations",),
        sections=(
            (
                "Allocations",
                "allocations",
                ["allocation_id", "order_reference", "qty_units", "allocation_status"],
            ),
        ),
    )


# The report handlers (crossdock_cli_reports) are re-exported here so
# the CLI registration below imports every leaf handler from this
# module; _list above reads FLOW_COLUMNS at call time.
from frostline.crossdock_cli_reports import BOARD_COLUMNS as BOARD_COLUMNS  # noqa: E402, I001, PLC0414
from frostline.crossdock_cli_reports import FLOW_COLUMNS  # noqa: E402
from frostline.crossdock_cli_reports import _report_board as _report_board  # noqa: E402, PLC0414
from frostline.crossdock_cli_reports import _report_dwell as _report_dwell  # noqa: E402, PLC0414
from frostline.crossdock_cli_reports import (  # noqa: E402
    _report_exceptions as _report_exceptions,  # noqa: PLC0414
)
from frostline.crossdock_cli_reports import (  # noqa: E402
    _report_throughput as _report_throughput,  # noqa: PLC0414
)

# Registration imports the re-exported report handlers above from this
# module, so it must come after them despite the alphabetical order.
from frostline.crossdock_cli_register import (  # noqa: E402
    _register_flows,
    _register_lanes,
    _register_reports,
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "crossdock", "cross-dock lanes, flows, and dispatch")
    _register_lanes(leaves)
    _register_flows(leaves)
    _register_reports(leaves)
