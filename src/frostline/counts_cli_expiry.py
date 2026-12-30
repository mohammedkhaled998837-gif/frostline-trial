"""Expiry leaf handlers for the count, damage, and expiry groups.

Split from :mod:`frostline.commands_counts` (which owns the count
and damage handlers plus registration) so each module stays
reviewable.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import counts_damage, counts_expiry
from frostline.command_common import emit_result
from frostline.render import emit, print_record, print_table


def _emit_sweep(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        emit(payload, as_json=True)
        return
    print_record(
        {
            key: payload[key]
            for key in ("as_of", "lots_expired", "units_quarantined", "units_flagged_in_place")
        }
    )
    if payload["lots"]:
        print_table(
            ["lot", "expiry", "units", "quarantined", "flagged", "reserved"],
            [
                [
                    lot["lot"],
                    lot["expiry_date"],
                    lot["units"],
                    lot["units_quarantined"],
                    lot["units_flagged_in_place"],
                    lot["reserved_units"],
                ]
                for lot in payload["lots"]
            ],
        )
    if payload["reserved_red_flags"]:
        print("RED FLAGS: reserved units on expired lots need a decision:")  # noqa: T201
        print_table(
            ["lot", "expiry", "location", "reserved", "allocations"],
            [
                [
                    flag["lot"],
                    flag["expiry_date"],
                    flag["location_code"],
                    flag["reserved_units"],
                    ",".join(str(item) for item in flag["allocation_ids"]),
                ]
                for flag in payload["reserved_red_flags"]
            ],
        )


def _expiry_sweep(args: argparse.Namespace) -> int:
    payload = counts_expiry.expiry_sweep(
        args.conn,
        as_of=args.as_of,
        move_to_quarantine=not args.no_move,
        actor=args.actor,
    )
    _emit_sweep(payload, as_json=args.json)
    return 0


def _expiry_near(args: argparse.Namespace) -> int:
    payload = counts_expiry.near_expiry(
        args.conn, days=args.days, as_of=args.as_of, customer_code=args.customer
    )
    return emit_result(args, payload)


def _expiry_release(args: argparse.Namespace) -> int:
    payload = counts_damage.release_quarantine(
        args.conn,
        lot_reference=args.lot,
        reason=args.reason,
        to_location_code=args.to,
        actor=args.actor,
    )
    return emit_result(args, payload)


def _expiry_dispose(args: argparse.Namespace) -> int:
    payload = counts_expiry.dispose_expired(
        args.conn, confirm=args.yes, customer_code=args.customer, actor=args.actor
    )
    if args.json:
        emit(payload, as_json=True)
        return 0
    print_record({key: payload[key] for key in ("lots_processed", "units_disposed")})
    if payload["lots"]:
        print_table(
            ["lot", "expiry", "disposed", "reserved left"],
            [
                [lot["lot"], lot["expiry_date"], lot["units_disposed"], lot["reserved_units_left"]]
                for lot in payload["lots"]
            ],
        )
    if payload["reserved_red_flags"]:
        print("Reserved units on expired lots were left untouched; see expiry sweep.")  # noqa: T201
    return 0


def _expiry_stock(args: argparse.Namespace) -> int:
    return emit_result(args, counts_expiry.expired_stock(args.conn))
