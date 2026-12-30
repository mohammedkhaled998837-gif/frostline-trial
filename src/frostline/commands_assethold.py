"""CLI group: the asset hold register.

Examples:
    frostline asset-holds place FORK-1 "Mast chain cracked" \
        --category damage --severity critical --review-by 2027-01-15
    frostline asset-holds list --status active
    frostline asset-holds show 1
    frostline asset-holds update 1 --review-by 2027-01-20
    frostline asset-holds check FORK-1
    frostline asset-holds release 1 --note "Chain replaced and load-tested"

One hold per asset is active at a time; placing a second is
refused naming the hold already in force. ``check`` exits 0
while the asset is clear and 1 while a hold is active, so
scripts can gate operating and transfer work on it. Releasing
keeps the row for history.
"""

from __future__ import annotations

from typing import Any

from frostline import assethold
from frostline.holds_cli import register_hold_group


def register(subparsers: Any) -> None:
    register_hold_group(
        subparsers,
        group_name="asset-holds",
        group_help="asset hold register",
        key="asset",
        key_help="asset code, e.g. FORK-1",
        code_column="asset_code",
        place_hold=assethold.place_hold,
        list_holds=assethold.list_holds,
        get_hold=assethold.get_hold,
        update_hold=assethold.update_hold,
        release_hold=assethold.release_hold,
        check_hold=assethold.check_asset_hold,
        categories=assethold.CATEGORIES,
        severities=assethold.SEVERITIES,
        statuses=assethold.STATUSES,
        default_category="safety",
        place_help="place a hold on an asset",
        reason_help='why, e.g. "Mast chain cracked"',
        list_help="list asset holds, newest first",
        list_key_help="only this asset code",
        show_help="show one asset hold",
        hold_id_help="asset hold id",
        update_help="reword an active asset hold",
        check_help="is the asset on hold? (exit 1 if so)",
        release_help="release a hold, keeping its history",
        release_note_help='why it was released, e.g. "Chain replaced and load-tested"',
    )
