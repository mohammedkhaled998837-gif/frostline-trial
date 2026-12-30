"""CLI group: operations planning (read-only plans, never applied).

Examples:
    frostline plan replenishment --threshold 25 --window-days 28
    frostline plan slotting --window-days 90 --prime-aisles 2
    frostline plan dock --day 2026-12-27 --doors D1,D2,D3 \\
        --inbound-minutes 70 --outbound-minutes 35 \\
        --day-start 07:00 --day-end 17:00
    frostline plan tasks --count-due-days 9 --expiry-within-days 6 \\
        --excursion-minutes 11 --receipt-minutes 22 \\
        --order-pick-minutes 33 --order-ship-minutes 44 \\
        --count-minutes 55 --expiry-sweep-minutes 66 \\
        --near-expiry-minutes 77 --invoice-overdue-minutes 88
    frostline plan capacity --days 14 --chamber FZ-01
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import planning_schedule
from frostline.command_common import group, leaf
from frostline.render import emit, print_table


def _cmd_dock(args: argparse.Namespace) -> int:
    doors: int | list[str] = (
        [door for door in args.doors.split(",") if door.strip()]
        if "," in args.doors or not args.doors.isdigit()
        else int(args.doors)
    )
    schedule = planning_schedule.dock_schedule(
        args.conn,
        day=args.day,
        doors=doors,
        inbound_minutes=args.inbound_minutes,
        outbound_minutes=args.outbound_minutes,
        day_start=args.day_start,
        day_end=args.day_end,
    )
    if args.json:
        emit(schedule, as_json=True)
        return 0
    rows = [
        [
            item["starts_at"][11:16],
            item["ends_at"][11:16],
            item["door"],
            item["kind"],
            item["reference"],
            item["customer_code"],
            item["units"],
            item["delayed_minutes"] or "",
        ]
        for item in schedule["assignments"]
    ]
    print_table(
        ["start", "end", "door", "kind", "reference", "customer", "units", "delayed min"],
        rows,
    )
    for conflict in schedule["conflicts"]:
        print(f"conflict: {conflict['reference']} ({conflict['kind']}): {conflict['reason']}")
    summary = schedule["summary"]
    print(
        f"{summary['assigned']}/{summary['appointments']} assigned, "
        f"{summary['conflicts']} conflicts, {summary['unscheduled_receipts']} unscheduled "
        f"receipts, {summary['unscheduled_orders']} unscheduled orders"
    )
    return 0


def _cmd_tasks(args: argparse.Namespace) -> int:
    queue = planning_schedule.task_queue(
        args.conn,
        as_of=args.as_of,
        count_due_days=args.count_due_days,
        expiry_within_days=args.expiry_within_days,
        minutes={
            "excursion": args.excursion_minutes,
            "receipt": args.receipt_minutes,
            "order_pick": args.order_pick_minutes,
            "order_ship": args.order_ship_minutes,
            "count": args.count_minutes,
            "expiry_sweep": args.expiry_sweep_minutes,
            "near_expiry": args.near_expiry_minutes,
            "invoice_overdue": args.invoice_overdue_minutes,
        },
        limit=args.limit,
    )
    if args.json:
        emit(queue, as_json=True)
        return 0
    rows = [
        [
            item["priority_score"],
            item["type"],
            item["reference"],
            item["estimated_minutes"],
            item["detail"],
        ]
        for item in queue["tasks"]
    ]
    print_table(["score", "type", "reference", "est min", "detail"], rows)
    summary = queue["summary"]
    print(f"{summary['tasks']} tasks, about {summary['estimated_minutes']} minutes of work")
    return 0


def _cmd_capacity(args: argparse.Namespace) -> int:
    forecast = planning_schedule.capacity_forecast(
        args.conn,
        days=args.days,
        as_of=args.as_of,
        chamber_code=args.chamber,
    )
    if args.json:
        emit(forecast, as_json=True)
        return 0
    for chamber in forecast["chambers"]:
        print(
            f"{chamber['chamber_code']} ({chamber['kind']}): "
            f"{chamber['current_units']}/{chamber['capacity_units']} units now, "
            f"peak {chamber['peak_projected_units']} in {forecast['days']} days"
        )
        rows = [
            [
                day["date"],
                day["inbound_units"],
                day["outbound_units"],
                day["projected_units"],
                f"{day['utilization_percent']}%" if day["utilization_percent"] is not None else "-",
            ]
            for day in chamber["daily"]
        ]
        print_table(["date", "in", "out", "projected", "utilization"], rows)
        for warning in chamber["warnings"]:
            print(f"warning: {warning}")
    for entry in forecast["excluded_inbound"]:
        print(
            f"excluded inbound: {entry['customer_code']} {entry['sku']} "
            f"{entry['units']} units -- {entry['reason']}"
        )
    return 0


def register(subparsers: Any) -> None:
    commands = group(
        subparsers,
        "plan",
        "operations planning: replenishment, slotting, dock, tasks, capacity",
    )

    replenishment = leaf(
        commands, "replenishment", "suggest reserve-to-pick-face refill moves", _cmd_replenishment
    )
    replenishment.add_argument(
        "--threshold",
        type=int,
        required=True,
        help=(
            "refill faces at or below this percent of target "
            "(operator/site planning policy; no default)"
        ),
    )
    replenishment.add_argument(
        "--par-level", type=int, help="target units per pick face (default: location capacity)"
    )
    replenishment.add_argument(
        "--window-days",
        type=int,
        required=True,
        help="pick-rate window in days (operator/site planning policy; no default)",
    )
    replenishment.add_argument("--chamber", help="only this chamber code")
    replenishment.add_argument("--as-of", help="plan date YYYY-MM-DD (default: today UTC)")
    replenishment.add_argument("--limit", type=int, default=100)

    slotting = leaf(
        commands, "slotting", "velocity classes and relocation suggestions", _cmd_slotting
    )
    slotting.add_argument(
        "--window-days",
        type=int,
        required=True,
        help="velocity window in days (operator/site planning policy; no default)",
    )
    slotting.add_argument(
        "--prime-aisles",
        type=int,
        required=True,
        help="aisles up to this number count as prime (operator/site planning policy; no default)",
    )
    slotting.add_argument("--as-of", help="analysis date YYYY-MM-DD (default: today UTC)")
    slotting.add_argument("--limit", type=int, default=100)

    dock = leaf(commands, "dock", "assign a day's appointments to dock doors", _cmd_dock)
    dock.add_argument("--day", help="plan date YYYY-MM-DD (default: today UTC)")
    dock.add_argument(
        "--doors",
        required=True,
        help="door count or comma-separated codes, e.g. D1,D2 "
        "(operator/site planning policy; no default)",
    )
    dock.add_argument(
        "--inbound-minutes",
        type=int,
        required=True,
        help="minutes per inbound appointment (operator/site planning policy; no default)",
    )
    dock.add_argument(
        "--outbound-minutes",
        type=int,
        required=True,
        help="minutes per outbound appointment (operator/site planning policy; no default)",
    )
    dock.add_argument(
        "--day-start",
        required=True,
        help="working day start HH:MM (operator/site planning policy; no default)",
    )
    dock.add_argument(
        "--day-end",
        required=True,
        help="working day end HH:MM (operator/site planning policy; no default)",
    )

    tasks = leaf(commands, "tasks", "today's labour queue by priority", _cmd_tasks)
    tasks.add_argument("--as-of", help="timestamp to plan from (default: now UTC)")
    tasks.add_argument(
        "--count-due-days",
        type=int,
        required=True,
        help="cycle counts due within this many days (operator/site planning policy; no default)",
    )
    tasks.add_argument(
        "--expiry-within-days",
        type=int,
        required=True,
        help="near-expiry window in days (operator/site planning policy; no default)",
    )
    for flag, label in (
        ("--excursion-minutes", "excursion task"),
        ("--receipt-minutes", "receipt task"),
        ("--order-pick-minutes", "order pick task"),
        ("--order-ship-minutes", "order ship task"),
        ("--count-minutes", "cycle count task"),
        ("--expiry-sweep-minutes", "expiry sweep task"),
        ("--near-expiry-minutes", "near-expiry task"),
        ("--invoice-overdue-minutes", "overdue invoice task"),
    ):
        tasks.add_argument(
            flag,
            type=int,
            required=True,
            help=f"estimated minutes per {label} (operator/site planning policy; no default)",
        )
    tasks.add_argument("--limit", type=int, default=100)

    capacity = leaf(commands, "capacity", "project chamber utilization", _cmd_capacity)
    capacity.add_argument(
        "--days",
        type=int,
        required=True,
        help="forecast horizon in days (operator/site planning policy; no default)",
    )
    capacity.add_argument("--as-of", help="forecast start YYYY-MM-DD (default: today UTC)")
    capacity.add_argument("--chamber", help="only this chamber code")


# Replenishment and slotting handlers live in ``planning_cli_placement``
# (split for size); re-exported here so registration sees one module.
from frostline.planning_cli_placement import (  # noqa: E402
    _cmd_replenishment,
    _cmd_slotting,
)
