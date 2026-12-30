"""CLI group: the container hold register.

Examples:
    frostline container-holds place MSKU-204 "Door seal torn" \
        --category damage --severity critical --review-by 2027-01-15
    frostline container-holds list --status active
    frostline container-holds show 1
    frostline container-holds update 1 --review-by 2027-01-20
    frostline container-holds check MSKU-204
    frostline container-holds release 1 --note "Customs cleared the box"

One hold per container is active at a time; placing a second
is refused naming the hold already in force. ``check`` exits 0
while the container is clear and 1 while a hold is active, so
scripts can gate stuffing and release work on it. Releasing
keeps the row for history.
"""

from __future__ import annotations

from typing import Any

from frostline import containerhold
from frostline.holds_cli import register_hold_group


def register(subparsers: Any) -> None:
    register_hold_group(
        subparsers,
        group_name="container-holds",
        group_help="container hold register",
        key="container",
        key_help="container plate, e.g. MSKU-204",
        code_column="container_plate",
        place_hold=containerhold.place_hold,
        list_holds=containerhold.list_holds,
        get_hold=containerhold.get_hold,
        update_hold=containerhold.update_hold,
        release_hold=containerhold.release_hold,
        check_hold=containerhold.check_container_hold,
        categories=containerhold.CATEGORIES,
        severities=containerhold.SEVERITIES,
        statuses=containerhold.STATUSES,
        default_category="safety",
        place_help="place a hold on a container",
        reason_help='why, e.g. "Door seal torn"',
        list_help="list container holds, newest first",
        list_key_help="only this container plate",
        show_help="show one container hold",
        hold_id_help="container hold id",
        update_help="reword an active container hold",
        check_help="is the container on hold? (exit 1 if so)",
        release_help="release a hold, keeping its history",
        release_note_help='why it was released, e.g. "Customs cleared the box"',
    )
