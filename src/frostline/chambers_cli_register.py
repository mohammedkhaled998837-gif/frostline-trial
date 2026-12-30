"""CLI registration for the chamber, sensor, reading, and excursion leaves.

Split from :mod:`frostline.commands_chambers` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline import chambers
from frostline.argsutil import add_pagination
from frostline.command_common import group
from frostline.command_common import leaf as _leaf
from frostline.commands_chambers import (
    _chamber_add,
    _chamber_list,
    _chamber_show,
    _chamber_summary,
    _chamber_update,
    _excursion_ack,
    _excursion_list,
    _excursion_report,
    _excursion_resolve,
    _excursion_show,
    _reading_add,
    _reading_history,
    _reading_list,
    _sensor_add,
    _sensor_calibrate,
    _sensor_calibration_due,
    _sensor_list,
    _sensor_show,
    _sensor_status,
)


def _register_chamber(subparsers: Any) -> None:
    chamber_sub = group(subparsers, "chamber", "temperature-controlled rooms")

    add = _leaf(chamber_sub, "add", "create a chamber", _chamber_add)
    add.add_argument("code", help="chamber code, for example FZ-01")
    add.add_argument("--name", required=True, help="display name")
    add.add_argument("--kind", required=True, choices=chambers.CHAMBER_KINDS)
    add.add_argument("--min-temp", required=True, help="minimum permitted temperature, Celsius")
    add.add_argument("--max-temp", required=True, help="maximum permitted temperature, Celsius")
    add.add_argument("--target-temp", required=True, help="target temperature, Celsius")
    add.add_argument(
        "--severity-minor-limit",
        required=True,
        help="excursion grading: deviation in Celsius up to this is minor, "
        "from the site policy (no default)",
    )
    add.add_argument(
        "--severity-major-limit",
        required=True,
        help="excursion grading: deviation in Celsius up to this is major, "
        "beyond it critical, from the site policy (no default)",
    )
    add.add_argument(
        "--severity-sustained-minutes",
        required=True,
        type=int,
        help="excursion grading: minutes sustained before the grade "
        "escalates one step, from the site policy (no default)",
    )

    listing = _leaf(chamber_sub, "list", "list chambers", _chamber_list)
    listing.add_argument("--kind", choices=chambers.CHAMBER_KINDS)
    listing.add_argument("--status", choices=chambers.CHAMBER_STATUSES)
    add_pagination(listing)

    show = _leaf(chamber_sub, "show", "show one chamber", _chamber_show)
    show.add_argument("code")

    update = _leaf(chamber_sub, "update", "update a chamber", _chamber_update)
    update.add_argument("code")
    update.add_argument("--name")
    update.add_argument("--kind", choices=chambers.CHAMBER_KINDS)
    update.add_argument("--min-temp", help="minimum permitted temperature, Celsius")
    update.add_argument("--max-temp", help="maximum permitted temperature, Celsius")
    update.add_argument("--target-temp", help="target temperature, Celsius")
    update.add_argument(
        "--severity-minor-limit",
        help="state excursion grading (all three together): minor deviation limit, Celsius",
    )
    update.add_argument(
        "--severity-major-limit",
        help="state excursion grading (all three together): major deviation limit, Celsius",
    )
    update.add_argument(
        "--severity-sustained-minutes",
        type=int,
        help="state excursion grading (all three together): sustained minutes to escalate",
    )
    update.add_argument("--status", choices=chambers.CHAMBER_STATUSES)

    summary = _leaf(chamber_sub, "summary", "operational snapshot of a chamber", _chamber_summary)
    summary.add_argument("code")


def _register_sensor(subparsers: Any) -> None:
    sensor_sub = group(subparsers, "sensor", "temperature sensors")

    add = _leaf(sensor_sub, "add", "mount a sensor in a chamber", _sensor_add)
    add.add_argument("code", help="sensor code, for example FZ-01-S1")
    add.add_argument("--chamber", required=True, help="chamber code")
    add.add_argument("--name")
    add.add_argument("--installed-at", help="ISO 8601 UTC timestamp")
    add.add_argument("--last-calibrated-at", help="ISO 8601 UTC timestamp")
    add.add_argument("--calibration-due-at", help="ISO 8601 UTC timestamp")

    listing = _leaf(sensor_sub, "list", "list sensors", _sensor_list)
    listing.add_argument("--chamber", help="only sensors in this chamber")
    listing.add_argument("--status", choices=chambers.SENSOR_STATUSES)
    add_pagination(listing)

    show = _leaf(sensor_sub, "show", "show one sensor", _sensor_show)
    show.add_argument("code")

    status = _leaf(sensor_sub, "status", "set a sensor's status", _sensor_status)
    status.add_argument("code")
    status.add_argument("status", choices=chambers.SENSOR_STATUSES)

    calibrate = _leaf(sensor_sub, "calibrate", "record a calibration", _sensor_calibrate)
    calibrate.add_argument("code")
    calibrate.add_argument("--at", help="calibration time, ISO 8601 UTC (default: now)")
    calibrate.add_argument(
        "--due-at",
        help="next calibration due time, ISO 8601 UTC; state this or "
        "--interval-days (one is required, no default)",
    )
    calibrate.add_argument(
        "--interval-days",
        type=int,
        help="days until next calibration, from the manufacturer guidance "
        "or site HACCP plan; state this or --due-at (one is required, no default)",
    )

    due = _leaf(
        sensor_sub, "calibration-due", "sensors due for calibration", _sensor_calibration_due
    )
    due.add_argument("--within-days", type=int, default=30)
    due.add_argument("--as-of", help="reference time, ISO 8601 UTC (default: now)")


def _register_reading(subparsers: Any) -> None:
    reading_sub = group(subparsers, "reading", "temperature readings")

    add = _leaf(reading_sub, "add", "record a temperature reading", _reading_add)
    add.add_argument("sensor", help="sensor code")
    add.add_argument("--temp", required=True, help="temperature in Celsius, for example -18.5")
    add.add_argument("--at", help="recorded time, ISO 8601 UTC (default: now)")
    add.add_argument("--source", default="manual", choices=chambers.READING_SOURCES)

    listing = _leaf(reading_sub, "list", "list readings, newest first", _reading_list)
    listing.add_argument("--sensor")
    listing.add_argument("--chamber")
    listing.add_argument("--since", help="ISO 8601 UTC timestamp")
    listing.add_argument("--until", help="ISO 8601 UTC timestamp")
    listing.add_argument("--out-of-range", action="store_true", help="only band breaches")
    add_pagination(listing)

    history = _leaf(reading_sub, "history", "temperature statistics for a window", _reading_history)
    history.add_argument("--sensor")
    history.add_argument("--chamber")
    history.add_argument("--since", help="ISO 8601 UTC timestamp")
    history.add_argument("--until", help="ISO 8601 UTC timestamp")


def _register_excursion(subparsers: Any) -> None:
    excursion_sub = group(subparsers, "excursion", "temperature excursion alerts")

    listing = _leaf(excursion_sub, "list", "list excursions, newest first", _excursion_list)
    listing.add_argument("--status", choices=chambers.EXCURSION_STATUSES)
    listing.add_argument("--chamber")
    listing.add_argument("--sensor")
    listing.add_argument("--severity", choices=chambers.EXCURSION_SEVERITIES)
    listing.add_argument("--ongoing", action="store_true", help="only excursions still in progress")
    add_pagination(listing)

    show = _leaf(excursion_sub, "show", "show one excursion", _excursion_show)
    show.add_argument("id", type=int)

    ack = _leaf(excursion_sub, "ack", "acknowledge an excursion", _excursion_ack)
    ack.add_argument("id", type=int)
    ack.add_argument("--note")

    resolve = _leaf(excursion_sub, "resolve", "resolve an excursion", _excursion_resolve)
    resolve.add_argument("id", type=int)
    resolve.add_argument("--note", required=True, help="what happened and what was done")

    report = _leaf(excursion_sub, "report", "aggregate excursion report", _excursion_report)
    report.add_argument("--chamber")
    report.add_argument("--since", help="ISO 8601 UTC timestamp")
    report.add_argument("--until", help="ISO 8601 UTC timestamp")
    report.add_argument("--status", choices=chambers.EXCURSION_STATUSES)
