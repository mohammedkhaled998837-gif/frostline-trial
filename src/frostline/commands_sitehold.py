"""CLI group: the site hold register.

Examples:
    frostline site-holds place NORTH "Roof leak over chamber row" \
        --category maintenance --severity critical --review-by 2027-01-15
    frostline site-holds list --status active
    frostline site-holds show 1
    frostline site-holds update 1 --review-by 2027-01-20
    frostline site-holds check NORTH
    frostline site-holds release 1 --note "Roof repaired and inspected"

One hold per site is active at a time; placing a second is
refused naming the hold already in force. ``check`` exits 0
while the site is clear and 1 while a hold is active, so
scripts can gate receiving and dispatch work on it. Releasing
keeps the row for history.
"""

from __future__ import annotations

from typing import Any

from frostline import sitehold
from frostline.holds_cli import register_hold_group


def register(subparsers: Any) -> None:
    register_hold_group(
        subparsers,
        group_name="site-holds",
        group_help="site hold register",
        key="site",
        key_help="site code, e.g. NORTH",
        code_column="site_code",
        place_hold=sitehold.place_hold,
        list_holds=sitehold.list_holds,
        get_hold=sitehold.get_hold,
        update_hold=sitehold.update_hold,
        release_hold=sitehold.release_hold,
        check_hold=sitehold.check_site_hold,
        categories=sitehold.CATEGORIES,
        severities=sitehold.SEVERITIES,
        statuses=sitehold.STATUSES,
        default_category="safety",
        place_help="place a hold on a site",
        reason_help='why, e.g. "Roof leak over chamber row"',
        list_help="list site holds, newest first",
        list_key_help="only this site code",
        show_help="show one site hold",
        hold_id_help="site hold id",
        update_help="reword an active site hold",
        check_help="is the site on hold? (exit 1 if so)",
        release_help="release a hold, keeping its history",
        release_note_help='why it was released, e.g. "Roof repaired and inspected"',
    )
