"""CLI group: the dock door access-hold register.

Examples:
    frostline door-holds place DOCK-1 "Leveller plate cracked" \
        --category damage --severity critical --review-by 2027-01-15
    frostline door-holds list --status active
    frostline door-holds show 1
    frostline door-holds update 1 --review-by 2027-01-20
    frostline door-holds check DOCK-1
    frostline door-holds release 1 --note "Leveller replaced and load-tested"

One hold per door is active at a time; placing a second is
refused naming the hold already in force. ``check`` exits 0
while the door is clear and 1 while a hold is active, so
scripts can gate bookings on it. Releasing keeps the row for
history.
"""

from __future__ import annotations

from typing import Any

from frostline import doorhold
from frostline.holds_cli import register_hold_group


def register(subparsers: Any) -> None:
    register_hold_group(
        subparsers,
        group_name="door-holds",
        group_help="dock door access-hold register",
        key="door",
        key_help="dock door code, e.g. DOCK-1",
        code_column="door_code",
        place_hold=doorhold.place_hold,
        list_holds=doorhold.list_holds,
        get_hold=doorhold.get_hold,
        update_hold=doorhold.update_hold,
        release_hold=doorhold.release_hold,
        check_hold=doorhold.check_door_hold,
        categories=doorhold.CATEGORIES,
        severities=doorhold.SEVERITIES,
        statuses=doorhold.STATUSES,
        default_category="safety",
        place_help="place an access hold on a dock door",
        reason_help='why, e.g. "Leveller plate cracked"',
        list_help="list dock door access holds, newest first",
        list_key_help="only this dock door code",
        show_help="show one dock door access hold",
        hold_id_help="dock door access hold id",
        update_help="reword an active dock door access hold",
        check_help="is the door on access hold? (exit 1 if so)",
        release_help="release an access hold, keeping its history",
        release_note_help='why it was released, e.g. "Leveller replaced and load-tested"',
    )
