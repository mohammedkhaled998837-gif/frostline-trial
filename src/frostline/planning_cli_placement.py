"""Planning CLI handlers: replenishment and slotting (split from commands_planning)."""

from __future__ import annotations

import argparse

from frostline import planning
from frostline.render import emit, print_table


def _cmd_replenishment(args: argparse.Namespace) -> int:
    plan = planning.replenishment_plan(
        args.conn,
        threshold_percent=args.threshold,
        par_level=args.par_level,
        window_days=args.window_days,
        chamber_code=args.chamber,
        as_of=args.as_of,
        limit=args.limit,
    )
    if args.json:
        emit(plan, as_json=True)
        return 0
    rows = [
        [
            item["pick_location_code"],
            f"{item['customer_code']}:{item['sku']}",
            item["on_hand_units"],
            item["target_units"],
            item["suggested_units"],
            item["uncovered_units"],
            item["days_of_cover"] if item["days_of_cover"] is not None else "-",
            ", ".join(
                f"{move['qty_units']} from {move['from_location_code']} ({move['lot_code']})"
                for move in item["moves"]
            )
            or "no reserve stock",
        ]
        for item in plan["suggestions"]
    ]
    print_table(
        ["pick face", "product", "on hand", "target", "move", "uncovered", "days cover", "from"],
        rows,
    )
    summary = plan["summary"]
    print(  # noqa: T201
        f"{summary['pick_faces_low']} low pick faces, {summary['units_to_move']} units "
        f"to move in {summary['moves']} moves, {summary['uncovered_units']} uncovered"
    )
    return 0


def _cmd_slotting(args: argparse.Namespace) -> int:
    analysis = planning.slotting_analysis(
        args.conn,
        window_days=args.window_days,
        prime_aisles=args.prime_aisles,
        as_of=args.as_of,
        limit=args.limit,
    )
    if args.json:
        emit(analysis, as_json=True)
        return 0
    rows = [
        [
            item["velocity_class"],
            f"{item['customer_code']}:{item['sku']}",
            item["picked_units"],
            item["from_location_code"],
            item["qty_units"],
            item["to_location_code"] or "(no space)",
            item["reason"],
        ]
        for item in analysis["suggestions"]
    ]
    print_table(
        ["class", "product", "picks", "from", "units", "to", "reason"],
        rows,
    )
    summary = analysis["summary"]
    print(  # noqa: T201
        f"{summary['products_classified']} products classified "
        f"(A {summary['a_class']}, B {summary['b_class']}, C {summary['c_class']}); "
        f"{summary['relocations_suggested']} relocations suggested, "
        f"{summary['relocations_with_destination']} with a destination"
    )
    return 0
