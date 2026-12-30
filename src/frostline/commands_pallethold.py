"""CLI group: the pallet hold register.

Examples:
    frostline pallet-holds place EUR-1 "Deck boards cracked" \
        --category damage --severity critical --review-by 2027-01-15
    frostline pallet-holds list --status active
    frostline pallet-holds show 1
    frostline pallet-holds update 1 --review-by 2027-01-20
    frostline pallet-holds check EUR-1
    frostline pallet-holds release 1 --note "Pool inspected and sorted"

One hold per pallet type is active at a time; placing a second
is refused naming the hold already in force. ``check`` exits 0
while the pool is clear and 1 while a hold is active, so
scripts can gate issue and exchange work on it. Releasing
keeps the row for history.
"""

from __future__ import annotations

from typing import Any

from frostline import pallethold
from frostline.holds_cli import register_hold_group


def register(subparsers: Any) -> None:
    register_hold_group(
        subparsers,
        group_name="pallet-holds",
        group_help="pallet hold register",
        key="pallet",
        key_help="pallet type code, e.g. EUR-1",
        code_column="pallet_code",
        place_hold=pallethold.place_hold,
        list_holds=pallethold.list_holds,
        get_hold=pallethold.get_hold,
        update_hold=pallethold.update_hold,
        release_hold=pallethold.release_hold,
        check_hold=pallethold.check_pallet_hold,
        categories=pallethold.CATEGORIES,
        severities=pallethold.SEVERITIES,
        statuses=pallethold.STATUSES,
        default_category="safety",
        place_help="place a hold on a pallet pool",
        reason_help='why, e.g. "Deck boards cracked"',
        list_help="list pallet holds, newest first",
        list_key_help="only this pallet type code",
        show_help="show one pallet hold",
        hold_id_help="pallet hold id",
        update_help="reword an active pallet hold",
        check_help="is the pallet pool on hold? (exit 1 if so)",
        release_help="release a hold, keeping its history",
        release_note_help='why it was released, e.g. "Pool inspected and sorted"',
    )
