"""CLI group: storage locations.

Examples:
    frostline location add A-01-2 --chamber FZ-01 --capacity 40
    frostline location bulk-add --chamber FZ-01 --aisle A --racks 1-12 --levels 1-4
    frostline location find --chamber FZ-01 --units 25
    frostline location occupancy --chamber FZ-01
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import locations
from frostline.argsutil import add_pagination
from frostline.command_common import emit_result, emit_rows, group, leaf
from frostline.errors import ValidationError
from frostline.render import emit

_TABLE_COLUMNS = [
    "code",
    "chamber_code",
    "kind",
    "status",
    "capacity_units",
    "units_stored",
    "units_reserved",
    "free_capacity",
]


def _cmd_add(args: argparse.Namespace) -> int:
    record = locations.create_location(
        args.conn,
        chamber_code=args.chamber,
        code=args.code,
        kind=args.kind,
        capacity_units=args.capacity,
        aisle=args.aisle,
        rack=args.rack,
        level=args.level,
        position=args.position,
        actor=args.actor,
    )
    return emit_result(args, record)


def _cmd_list(args: argparse.Namespace) -> int:
    rows = locations.list_locations(
        args.conn,
        chamber_code=args.chamber,
        kind=args.kind,
        status=args.status,
        limit=args.limit,
        offset=args.offset,
    )
    return emit_rows(args, rows, _TABLE_COLUMNS)


def _cmd_show(args: argparse.Namespace) -> int:
    return emit_result(args, locations.get_location(args.conn, args.code))


def _cmd_update(args: argparse.Namespace) -> int:
    record = locations.update_location(
        args.conn,
        args.code,
        capacity_units=args.capacity,
        status=args.status,
        aisle=args.aisle,
        rack=args.rack,
        level=args.level,
        position=args.position,
        actor=args.actor,
    )
    return emit_result(args, record)


def _cmd_occupancy(args: argparse.Namespace) -> int:
    rows = locations.occupancy(args.conn, code=args.code, chamber_code=args.chamber)
    return emit_rows(args, rows, _TABLE_COLUMNS)


def _parse_range(text: str, *, field: str) -> tuple[int, int]:
    """Parse ``3`` or ``1-12`` into an inclusive (from, to) pair."""
    cleaned = text.strip()
    parts = cleaned.split("-")
    try:
        if len(parts) == 1:
            value = int(parts[0])
            return value, value
        if len(parts) == 2:
            return int(parts[0]), int(parts[1])
    except ValueError:
        pass
    raise ValidationError(f"{field} must be a number or range like 1-12, got {text!r}")


def _cmd_bulk_add(args: argparse.Namespace) -> int:
    rack_from, rack_to = _parse_range(args.racks, field="racks")
    level_from, level_to = _parse_range(args.levels, field="levels")
    position_from, position_to = _parse_range(args.positions, field="positions")
    created = locations.bulk_create_locations(
        args.conn,
        chamber_code=args.chamber,
        aisle=args.aisle,
        rack_from=rack_from,
        rack_to=rack_to,
        level_from=level_from,
        level_to=level_to,
        position_from=position_from,
        position_to=position_to,
        kind=args.kind,
        capacity_units=args.capacity,
        code_pattern=args.pattern,
        actor=args.actor,
    )
    if args.json:
        emit(created, as_json=True)
    else:
        codes = [str(row["code"]) for row in created]
        print(f"created {len(codes)} locations in chamber {args.chamber.upper()}:")
        print(", ".join(codes))
    return 0


def _cmd_find(args: argparse.Namespace) -> int:
    rows = locations.find_available(
        args.conn,
        chamber_code=args.chamber,
        units=args.units,
        kind=args.kind,
        limit=args.limit,
    )
    return emit_rows(args, rows, _TABLE_COLUMNS)


def register(subparsers: Any) -> None:
    commands = group(subparsers, "location", "storage locations inside chambers")
    _register_basic(commands)
    _register_layout(commands)


def _register_basic(commands: Any) -> None:
    add = leaf(commands, "add", "create one location", _cmd_add)
    add.add_argument("code", help="location code, unique across the site (e.g. A-01-2)")
    add.add_argument("--chamber", required=True, help="chamber code")
    add.add_argument(
        "--kind",
        default="pallet",
        choices=list(locations.LOCATION_KINDS),
        help="slot kind (default: pallet)",
    )
    add.add_argument(
        "--capacity",
        type=int,
        default=0,
        help="capacity in units; 0 means uncapacitated (default: 0)",
    )
    add.add_argument("--aisle", default="", help="aisle label")
    add.add_argument("--rack", default="", help="rack label")
    add.add_argument("--level", default="", help="level label")
    add.add_argument("--position", default="", help="position label")

    listing = leaf(commands, "list", "list locations in walk order", _cmd_list)
    listing.add_argument("--chamber", help="only this chamber code")
    listing.add_argument("--kind", choices=list(locations.LOCATION_KINDS))
    listing.add_argument("--status", choices=list(locations.LOCATION_STATUSES))
    add_pagination(listing)

    show = leaf(commands, "show", "show one location with occupancy", _cmd_show)
    show.add_argument("code")

    update = leaf(commands, "update", "update capacity, address, or status", _cmd_update)
    update.add_argument("code")
    update.add_argument("--capacity", type=int, help="new capacity in units (0 = uncapacitated)")
    update.add_argument("--status", choices=list(locations.LOCATION_STATUSES))
    update.add_argument("--aisle")
    update.add_argument("--rack")
    update.add_argument("--level")
    update.add_argument("--position")


def _register_layout(commands: Any) -> None:
    occupancy = leaf(commands, "occupancy", "occupancy for a location or chamber", _cmd_occupancy)
    occupancy.add_argument("code", nargs="?", help="single location code")
    occupancy.add_argument("--chamber", help="every location in this chamber")

    bulk = leaf(commands, "bulk-add", "lay out a rack range in one operation", _cmd_bulk_add)
    bulk.add_argument("--chamber", required=True, help="chamber code")
    bulk.add_argument("--aisle", required=True, help="aisle label, e.g. A")
    bulk.add_argument("--racks", required=True, help="rack range, e.g. 1-12")
    bulk.add_argument("--levels", required=True, help="level range, e.g. 1-4")
    bulk.add_argument("--positions", default="1", help="position range (default: 1)")
    bulk.add_argument(
        "--pattern",
        default="{aisle}-{rack:02d}-{level}",
        help="code pattern over {aisle} {rack} {level} {position}",
    )
    bulk.add_argument("--kind", default="pallet", choices=list(locations.LOCATION_KINDS))
    bulk.add_argument("--capacity", type=int, default=0, help="capacity per location")

    find = leaf(commands, "find", "find locations that can take more units", _cmd_find)
    find.add_argument("--chamber", required=True, help="chamber code")
    find.add_argument("--units", type=int, required=True, help="units to fit")
    find.add_argument("--kind", choices=list(locations.LOCATION_KINDS))
    find.add_argument("--limit", type=int, default=20)
