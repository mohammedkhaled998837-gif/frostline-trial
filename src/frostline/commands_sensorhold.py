"""CLI group: the sensor hold register.

Examples:
    frostline sensor-holds place FZ-01-S1 "Drifting 2 degrees high" \
        --category drift --severity critical --review-by 2027-01-15
    frostline sensor-holds list --status active
    frostline sensor-holds show 1
    frostline sensor-holds update 1 --review-by 2027-01-20
    frostline sensor-holds check FZ-01-S1
    frostline sensor-holds release 1 --note "Recalibrated against reference"

One hold per sensor is active at a time; placing a second is
refused naming the hold already in force. ``check`` exits 0
while the sensor is clear and 1 while a hold is active, so
scripts can gate reading trust on it. Releasing keeps the row
for history.
"""

from __future__ import annotations

from typing import Any

from frostline import sensorhold
from frostline.holds_cli import register_hold_group


def register(subparsers: Any) -> None:
    register_hold_group(
        subparsers,
        group_name="sensor-holds",
        group_help="sensor hold register",
        key="sensor",
        key_help="sensor code, e.g. FZ-01-S1",
        code_column="sensor_code",
        place_hold=sensorhold.place_hold,
        list_holds=sensorhold.list_holds,
        get_hold=sensorhold.get_hold,
        update_hold=sensorhold.update_hold,
        release_hold=sensorhold.release_hold,
        check_hold=sensorhold.check_sensor_hold,
        categories=sensorhold.CATEGORIES,
        severities=sensorhold.SEVERITIES,
        statuses=sensorhold.STATUSES,
        default_category="calibration",
        place_help="place a hold on a sensor",
        reason_help='why, e.g. "Drifting 2 degrees high"',
        list_help="list sensor holds, newest first",
        list_key_help="only this sensor code",
        show_help="show one sensor hold",
        hold_id_help="sensor hold id",
        update_help="reword an active sensor hold",
        check_help="is the sensor on hold? (exit 1 if so)",
        release_help="release a hold, keeping its history",
        release_note_help='why it was released, e.g. "Recalibrated against reference"',
    )
