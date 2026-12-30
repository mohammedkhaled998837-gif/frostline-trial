"""CLI group: the vehicle hold register.

Examples:
    frostline vehicle-holds place TRL-204 "Landing leg cracked" \
        --category damage --severity critical --review-by 2027-01-15
    frostline vehicle-holds list --status active
    frostline vehicle-holds show 1
    frostline vehicle-holds update 1 --review-by 2027-01-20
    frostline vehicle-holds check TRL-204
    frostline vehicle-holds release 1 --note "Leg replaced and inspected"

One hold per vehicle is active at a time; placing a second is
refused naming the hold already in force. ``check`` exits 0
while the vehicle is clear and 1 while a hold is active, so
scripts can gate dispatch and loading work on it. Releasing
keeps the row for history.
"""

from __future__ import annotations

from typing import Any

from frostline import vehiclehold
from frostline.holds_cli import register_hold_group


def register(subparsers: Any) -> None:
    register_hold_group(
        subparsers,
        group_name="vehicle-holds",
        group_help="vehicle hold register",
        key="vehicle",
        key_help="vehicle plate, e.g. TRL-204",
        code_column="vehicle_plate",
        place_hold=vehiclehold.place_hold,
        list_holds=vehiclehold.list_holds,
        get_hold=vehiclehold.get_hold,
        update_hold=vehiclehold.update_hold,
        release_hold=vehiclehold.release_hold,
        check_hold=vehiclehold.check_vehicle_hold,
        categories=vehiclehold.CATEGORIES,
        severities=vehiclehold.SEVERITIES,
        statuses=vehiclehold.STATUSES,
        default_category="safety",
        place_help="place a hold on a vehicle",
        reason_help='why, e.g. "Landing leg cracked"',
        list_help="list vehicle holds, newest first",
        list_key_help="only this vehicle plate",
        show_help="show one vehicle hold",
        hold_id_help="vehicle hold id",
        update_help="reword an active vehicle hold",
        check_help="is the vehicle on hold? (exit 1 if so)",
        release_help="release a hold, keeping its history",
        release_note_help='why it was released, e.g. "Leg replaced and inspected"',
    )
