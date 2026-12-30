"""CLI groups: sites and inter-site transfers.

Examples:
    frostline site add NORTH --name "North cold store" --timezone Europe/Berlin
    frostline site assign FZ-01 --site NORTH
    frostline site summary NORTH
    frostline transfer create --from NORTH --to SOUTH \\
        --line ACME:PEAS:LOT-1:A-01-1:B-01-1:40
    frostline transfer dispatch TRF-2026-0001
    frostline transfer arrive TRF-2026-0001 --line 1:38:2:Q-01
    frostline transfer in-transit --site SOUTH
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import sites
from frostline.command_common import emit_result
from frostline.errors import ValidationError
from frostline.render import emit, print_table


def _cmd_site_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        sites.create_site(
            args.conn,
            code=args.code,
            name=args.name,
            timezone=args.timezone,
            city=args.city,
            country=args.country,
            actor=args.actor,
        ),
    )


def _cmd_site_list(args: argparse.Namespace) -> int:
    rows = sites.list_sites(
        args.conn, status=args.status, search=args.search, limit=args.limit, offset=args.offset
    )
    if args.json:
        emit(rows, as_json=True)
        return 0
    print_table(
        ["code", "name", "timezone", "city", "status", "chambers"],
        [
            [r["code"], r["name"], r["timezone"], r["city"], r["status"], r["chamber_count"]]
            for r in rows
        ],
    )
    return 0


def _cmd_site_show(args: argparse.Namespace) -> int:
    return emit_result(args, sites.get_site(args.conn, args.code))


def _cmd_site_update(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        sites.update_site(
            args.conn,
            args.code,
            name=args.name,
            timezone=args.timezone,
            city=args.city,
            country=args.country,
            actor=args.actor,
        ),
    )


def _cmd_site_status(args: argparse.Namespace) -> int:
    return emit_result(
        args, sites.set_site_status(args.conn, args.code, args.status, actor=args.actor)
    )


def _cmd_site_assign(args: argparse.Namespace) -> int:
    if bool(args.site) == bool(args.clear):
        raise ValidationError("pass exactly one of --site CODE or --clear")
    return emit_result(
        args,
        sites.assign_chamber(
            args.conn, args.chamber, None if args.clear else args.site, actor=args.actor
        ),
    )


def _cmd_site_summary(args: argparse.Namespace) -> int:
    return emit_result(args, sites.site_summary(args.conn, args.code))


def _cmd_site_occupancy(args: argparse.Namespace) -> int:
    rows = sites.site_occupancy(args.conn, args.site)
    if args.json:
        emit(rows, as_json=True)
        return 0
    print_table(
        ["site", "chambers", "locations", "capacity", "occupied", "reserved", "occupancy %"],
        [
            [
                r["site_code"],
                r["chambers"],
                r["locations"],
                r["capacity_units"],
                r["occupied_units"],
                r["reserved_units"],
                r["occupancy_percent"] if r["occupancy_percent"] is not None else "-",
            ]
            for r in rows
        ],
    )
    return 0


def _cmd_site_stock(args: argparse.Namespace) -> int:
    rows = sites.site_stock(args.conn, args.code, customer_code=args.customer, limit=args.limit)
    if args.json:
        emit(rows, as_json=True)
        return 0
    print_table(
        ["customer", "sku", "lot", "expiry", "chamber", "location", "qty", "reserved"],
        [
            [
                r["customer_code"],
                r["sku"],
                r["lot_code"],
                r["expiry_date"] or "-",
                r["chamber_code"],
                r["location_code"],
                r["qty_units"],
                r["reserved_units"],
            ]
            for r in rows
        ],
    )
    return 0


def register(subparsers: Any) -> None:
    _register_site(subparsers)
    _register_transfer(subparsers)


# Transfer names bind first: sites_cli_register imports them from here.
from frostline.sites_transfer_cli import _cmd_transfer_arrive as _cmd_transfer_arrive  # noqa: E402, I001, PLC0414
from frostline.sites_transfer_cli import _cmd_transfer_cancel as _cmd_transfer_cancel  # noqa: E402, PLC0414
from frostline.sites_transfer_cli import _cmd_transfer_create as _cmd_transfer_create  # noqa: E402, PLC0414
from frostline.sites_transfer_cli import _cmd_transfer_dispatch as _cmd_transfer_dispatch  # noqa: E402, PLC0414
from frostline.sites_transfer_cli import _cmd_transfer_in_transit as _cmd_transfer_in_transit  # noqa: E402, PLC0414
from frostline.sites_transfer_cli import _cmd_transfer_list as _cmd_transfer_list  # noqa: E402, PLC0414
from frostline.sites_transfer_cli import _cmd_transfer_show as _cmd_transfer_show  # noqa: E402, PLC0414
from frostline.sites_transfer_cli import _parse_arrival_line as _parse_arrival_line  # noqa: E402, PLC0414
from frostline.sites_transfer_cli import _parse_create_line as _parse_create_line  # noqa: E402, PLC0414
from frostline.sites_transfer_cli import _transfer_view as _transfer_view  # noqa: E402, PLC0414
from frostline.sites_cli_register import _register_site  # noqa: E402
from frostline.sites_cli_register import _register_site_reports as _register_site_reports  # noqa: E402, PLC0414
from frostline.sites_cli_register import _register_transfer  # noqa: E402
