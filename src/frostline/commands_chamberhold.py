"""CLI group: the chamber access-hold register.

Examples:
    frostline chamber-holds place FZ-01 "Refrigerant leak at evaporator" \
        --category safety --severity critical --review-by 2027-01-15
    frostline chamber-holds list --status active
    frostline chamber-holds show 1
    frostline chamber-holds update 1 --review-by 2027-01-20
    frostline chamber-holds check FZ-01
    frostline chamber-holds release 1 --note "Leak repaired and chamber aired"

One hold per chamber is active at a time; placing a second is
refused naming the hold already in force. ``check`` exits 0
while the chamber is clear and 1 while a hold is active, so
scripts can gate entry and stock movement on it. Releasing
keeps the row for history.
"""

from __future__ import annotations

from typing import Any

from frostline import chamberhold
from frostline.holds_cli import register_hold_group


def register(subparsers: Any) -> None:
    register_hold_group(
        subparsers,
        group_name="chamber-holds",
        group_help="chamber access-hold register",
        key="chamber",
        key_help="chamber code, e.g. FZ-01",
        code_column="chamber_code",
        place_hold=chamberhold.place_hold,
        list_holds=chamberhold.list_holds,
        get_hold=chamberhold.get_hold,
        update_hold=chamberhold.update_hold,
        release_hold=chamberhold.release_hold,
        check_hold=chamberhold.check_chamber_hold,
        categories=chamberhold.CATEGORIES,
        severities=chamberhold.SEVERITIES,
        statuses=chamberhold.STATUSES,
        default_category="safety",
        place_help="place an access hold on a chamber",
        reason_help='why, e.g. "Refrigerant leak at evaporator"',
        list_help="list chamber access holds, newest first",
        list_key_help="only this chamber code",
        show_help="show one chamber access hold",
        hold_id_help="chamber access hold id",
        update_help="reword an active chamber access hold",
        check_help="is the chamber on access hold? (exit 1 if so)",
        release_help="release an access hold, keeping its history",
        release_note_help='why it was released, e.g. "Leak repaired and chamber aired"',
    )
