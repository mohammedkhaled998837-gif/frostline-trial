"""CLI registration for the site and transfer group leaves.

Split from :mod:`frostline.commands_sites` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline import sites
from frostline.argsutil import add_pagination
from frostline.command_common import group, leaf
from frostline.commands_sites import (
    _cmd_site_add,
    _cmd_site_assign,
    _cmd_site_list,
    _cmd_site_occupancy,
    _cmd_site_show,
    _cmd_site_status,
    _cmd_site_stock,
    _cmd_site_summary,
    _cmd_site_update,
    _cmd_transfer_arrive,
    _cmd_transfer_cancel,
    _cmd_transfer_create,
    _cmd_transfer_dispatch,
    _cmd_transfer_in_transit,
    _cmd_transfer_list,
    _cmd_transfer_show,
)


def _register_site(subparsers: Any) -> None:
    site_commands = group(subparsers, "site", "sites (physical cold stores) and their reports")

    add = leaf(site_commands, "add", "register a site", _cmd_site_add)
    add.add_argument("code")
    add.add_argument("--name", required=True)
    add.add_argument("--timezone", default="UTC", help="IANA name, e.g. Europe/Berlin")
    add.add_argument("--city", default="")
    add.add_argument("--country", default="")

    listing = leaf(site_commands, "list", "list sites", _cmd_site_list)
    listing.add_argument("--status", choices=sites.SITE_STATUSES)
    listing.add_argument("--search")
    add_pagination(listing)

    show = leaf(site_commands, "show", "show one site", _cmd_site_show)
    show.add_argument("code")

    update = leaf(site_commands, "update", "edit site details", _cmd_site_update)
    update.add_argument("code")
    update.add_argument("--name")
    update.add_argument("--timezone")
    update.add_argument("--city")
    update.add_argument("--country")

    status = leaf(site_commands, "status", "set site status", _cmd_site_status)
    status.add_argument("code")
    status.add_argument("status", choices=sites.SITE_STATUSES)

    assign = leaf(site_commands, "assign", "assign a chamber to a site", _cmd_site_assign)
    assign.add_argument("chamber")
    assign.add_argument("--site", help="site code")
    assign.add_argument("--clear", action="store_true", help="unassign the chamber")

    _register_site_reports(site_commands)


def _register_site_reports(site_commands: Any) -> None:
    summary = leaf(
        site_commands, "summary", "stock, excursions, transfers at a site", _cmd_site_summary
    )
    summary.add_argument("code")

    occupancy = leaf(site_commands, "occupancy", "capacity use per site", _cmd_site_occupancy)
    occupancy.add_argument("--site", help="only this site code")

    stock = leaf(site_commands, "stock", "on-hand stock at a site", _cmd_site_stock)
    stock.add_argument("code")
    stock.add_argument("--customer", help="only this customer code")
    stock.add_argument("--limit", type=int, default=500)


def _register_transfer(subparsers: Any) -> None:
    transfer_commands = group(subparsers, "transfer", "inter-site transfers")

    create = leaf(transfer_commands, "create", "create a draft transfer", _cmd_transfer_create)
    create.add_argument("--from", dest="from_site", required=True, help="source site code")
    create.add_argument("--to", dest="to_site", required=True, help="destination site code")
    create.add_argument(
        "--line",
        action="append",
        required=True,
        metavar="CUSTOMER:SKU:LOT:FROM:TO:QTY",
        help="one transfer line; repeat for more",
    )
    create.add_argument("--reference", help="default: generated TRF-YYYY-NNNN")
    create.add_argument("--carrier")
    create.add_argument("--note")

    tlist = leaf(transfer_commands, "list", "list transfers", _cmd_transfer_list)
    tlist.add_argument("--status", choices=sites.TRANSFER_STATUSES)
    tlist.add_argument("--from", dest="from_site", help="source site code")
    tlist.add_argument("--to", dest="to_site", help="destination site code")
    add_pagination(tlist)

    tshow = leaf(transfer_commands, "show", "show one transfer", _cmd_transfer_show)
    tshow.add_argument("reference")

    dispatch = leaf(transfer_commands, "dispatch", "send a draft transfer", _cmd_transfer_dispatch)
    dispatch.add_argument("reference")

    cancel = leaf(transfer_commands, "cancel", "cancel a draft transfer", _cmd_transfer_cancel)
    cancel.add_argument("reference")

    arrive = leaf(transfer_commands, "arrive", "record an arrival", _cmd_transfer_arrive)
    arrive.add_argument("reference")
    arrive.add_argument(
        "--line",
        action="append",
        metavar="LINE_ID:RECEIVED:DAMAGED[:QUARANTINE]",
        help="one arrival line; repeat for more",
    )
    arrive.add_argument("--close", action="store_true", help="book units still in transit as short")
    arrive.add_argument("--damage-reason")

    transit = leaf(transfer_commands, "in-transit", "units on the road", _cmd_transfer_in_transit)
    transit.add_argument("--site", help="only transfers touching this site")
