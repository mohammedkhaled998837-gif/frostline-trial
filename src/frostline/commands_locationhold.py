"""CLI group: the location hold register.

Examples:
    frostline location-holds place A-01-2 "Rack upright bent" \
        --category structural --severity critical --review-by 2027-01-15
    frostline location-holds list --status active
    frostline location-holds show 1
    frostline location-holds update 1 --review-by 2027-01-20
    frostline location-holds check A-01-2
    frostline location-holds release 1 --note "Upright replaced and inspected"

One hold per location is active at a time; placing a second is
refused naming the hold already in force. ``check`` exits 0
while the location is clear and 1 while a hold is active, so
scripts can gate putaway and picking on it. Releasing keeps
the row for history.
"""

from __future__ import annotations

from typing import Any

from frostline import locationhold
from frostline.holds_cli import register_hold_group


def register(subparsers: Any) -> None:
    register_hold_group(
        subparsers,
        group_name="location-holds",
        group_help="location hold register",
        key="location",
        key_help="location code, e.g. A-01-2",
        code_column="location_code",
        place_hold=locationhold.place_hold,
        list_holds=locationhold.list_holds,
        get_hold=locationhold.get_hold,
        update_hold=locationhold.update_hold,
        release_hold=locationhold.release_hold,
        check_hold=locationhold.check_location_hold,
        categories=locationhold.CATEGORIES,
        severities=locationhold.SEVERITIES,
        statuses=locationhold.STATUSES,
        default_category="safety",
        place_help="place a hold on a location",
        reason_help='why, e.g. "Rack upright bent"',
        list_help="list location holds, newest first",
        list_key_help="only this location code",
        show_help="show one location hold",
        hold_id_help="location hold id",
        update_help="reword an active location hold",
        check_help="is the location on hold? (exit 1 if so)",
        release_help="release a hold, keeping its history",
        release_note_help='why it was released, e.g. "Upright replaced and inspected"',
    )
