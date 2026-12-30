"""CLI group: units of measure.

Examples:
    frostline units seed
    frostline units create case24 "case of 24" count --factor 24
    frostline units create tote "600 litre tote" volume --factor 600
    frostline units list --dimension mass
    frostline units show lb
    frostline units convert 2.5 lb kg
    frostline units convert 3 dz ea --places 0
    frostline units retire case24 --reason "supplier changed pack size"
    frostline units reactivate case24

A unit's factor is its exact size in the dimension's base unit
(kilogram, litre, each), given either as ``--factor`` with an exact
decimal or fraction (``0.45359237``, ``1/1000``) or as
``--factor-num``/``--factor-den``. Codes, dimensions, and factors
never change after creation; retire a unit and register a new code
instead. ``convert`` prints the Decimal result rounded half-up to
``--places`` places beside the exact fraction.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import units
from frostline.command_common import emit_result, emit_rows, group, leaf
from frostline.errors import ValidationError

_UNIT_COLUMNS = ["code", "name", "dimension", "factor", "factor_decimal", "status"]


def _create(args: argparse.Namespace) -> int:
    if args.factor is not None and (args.factor_num is not None or args.factor_den is not None):
        raise ValidationError("give either --factor or --factor-num/--factor-den, not both")
    if args.factor is not None:
        factor_num, factor_den = units.parse_factor(args.factor)
    else:
        factor_num = args.factor_num if args.factor_num is not None else 1
        factor_den = args.factor_den if args.factor_den is not None else 1
    return emit_result(
        args,
        units.create_unit(
            args.conn,
            args.code,
            args.name,
            args.dimension,
            factor_num=factor_num,
            factor_den=factor_den,
            description=args.description or "",
            actor=args.actor,
        ),
    )


def _list(args: argparse.Namespace) -> int:
    return emit_rows(
        args,
        units.list_units(
            args.conn,
            dimension=args.dimension,
            include_retired=args.include_retired,
            limit=args.limit,
            offset=args.offset,
        ),
        _UNIT_COLUMNS,
    )


def _show(args: argparse.Namespace) -> int:
    return emit_result(args, units.get_unit(args.conn, args.code))


def _update(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        units.update_unit(
            args.conn, args.code, name=args.name, description=args.description, actor=args.actor
        ),
    )


def _retire(args: argparse.Namespace) -> int:
    return emit_result(
        args, units.retire_unit(args.conn, args.code, reason=args.reason or "", actor=args.actor)
    )


def _reactivate(args: argparse.Namespace) -> int:
    return emit_result(args, units.reactivate_unit(args.conn, args.code, actor=args.actor))


def _seed(args: argparse.Namespace) -> int:
    return emit_result(args, units.seed_standard_units(args.conn, actor=args.actor))


def _convert(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        units.convert(args.conn, args.quantity, args.from_unit, args.to_unit, places=args.places),
    )


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "units", "units of measure registry and conversion")
    create = leaf(leaves, "create", "register a unit with an exact base factor", _create)
    create.add_argument("code", help="unit code, e.g. kg, lb, ml, dz")
    create.add_argument("name", help='unit name, e.g. "case of 24"')
    create.add_argument("dimension", choices=list(units.DIMENSIONS))
    create.add_argument(
        "--factor",
        metavar="FACTOR",
        help="exact size in base units, as a decimal or fraction (0.45359237, 1/1000)",
    )
    create.add_argument("--factor-num", type=int, help="factor numerator (with --factor-den)")
    create.add_argument("--factor-den", type=int, help="factor denominator (with --factor-num)")
    create.add_argument("--description", help="what this unit is used for")
    list_leaf = leaf(leaves, "list", "list units, smallest factor first", _list)
    list_leaf.add_argument("--dimension", choices=list(units.DIMENSIONS))
    list_leaf.add_argument("--include-retired", action="store_true", help="also show retired units")
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show", "show one unit with its exact factor", _show)
    show.add_argument("code")
    update = leaf(leaves, "update", "edit a unit's name or description", _update)
    update.add_argument("code")
    update.add_argument("--name", help="new display name")
    update.add_argument("--description", help="new description")
    retire = leaf(leaves, "retire", "retire a unit (refused for new conversions)", _retire)
    retire.add_argument("code")
    retire.add_argument("--reason", help="why the unit is being retired")
    reactivate = leaf(leaves, "reactivate", "bring a retired unit back into use", _reactivate)
    reactivate.add_argument("code")
    leaf(leaves, "seed", "install the standard metric/imperial units", _seed)
    convert = leaf(leaves, "convert", "convert a quantity between units", _convert)
    convert.add_argument("quantity", help="exact decimal quantity, e.g. 2.5")
    convert.add_argument("from_unit", metavar="FROM", help="source unit code")
    convert.add_argument("to_unit", metavar="TO", help="target unit code")
    convert.add_argument(
        "--places", type=int, default=6, help="decimal places in the result (0-12, default 6)"
    )
