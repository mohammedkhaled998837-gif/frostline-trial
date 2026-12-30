"""CLI registration for the mapping group leaves.

Split from :mod:`frostline.commands_mapping` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline import mapping
from frostline.command_common import group, leaf
from frostline.commands_mapping import (
    _calibration_list,
    _calibration_plan,
    _calibration_record,
    _placement_add,
    _placement_list,
    _readings_add,
    _readings_import,
    _study_cancel,
    _study_complete,
    _study_create,
    _study_list,
    _study_show,
    _study_start,
)


def _register_studies(leaves: Any) -> None:
    sub = group(leaves, "study", "mapping study lifecycle")
    create = leaf(sub, "create", "open a draft mapping study", _study_create)
    create.add_argument("chamber")
    create.add_argument("--from", dest="window_from", required=True, help="window start, UTC ISO")
    create.add_argument("--to", dest="window_to", required=True, help="window end, UTC ISO")
    create.add_argument("--protocol", default="", help="how the study is run")
    create.add_argument("--tolerance", default="2", help="max placement-mean spread, Celsius")
    create.add_argument("--min-readings", type=int, default=1)
    create.add_argument("--note", default="")
    listing = leaf(sub, "list", "list mapping studies", _study_list)
    listing.add_argument("--chamber")
    listing.add_argument("--status", choices=mapping.STUDY_STATUSES)
    listing.add_argument("--limit", type=int, default=100)
    for name, help_text, handler in (
        ("show", "show a mapping study", _study_show),
        ("start", "start a draft study", _study_start),
        ("complete", "complete a running study and stamp its verdict", _study_complete),
        ("cancel", "cancel a draft or running study", _study_cancel),
    ):
        parser = leaf(sub, name, help_text, handler)
        parser.add_argument("number")


def _register_placements(leaves: Any) -> None:
    sub = group(leaves, "placement", "logger placements in a study")
    add = leaf(sub, "add", "place a logger in a study", _placement_add)
    add.add_argument("number")
    add.add_argument("label")
    add.add_argument("--sensor", help="registered sensor code taking part")
    add.add_argument("--logger", help="temporary logger code")
    add.add_argument("--zone", default="")
    add.add_argument("--level", default="")
    add.add_argument("--height-mm", type=int)
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list placements in a study", _placement_list)
    listing.add_argument("number")


def _register_readings(leaves: Any) -> None:
    sub = group(leaves, "readings", "study reading evidence")
    importing = leaf(sub, "import", "import readings from a CSV file", _readings_import)
    importing.add_argument("number")
    importing.add_argument("file", help="CSV with label,recorded_at,temp header")
    add = leaf(sub, "add", "record one manual reading", _readings_add)
    add.add_argument("number")
    add.add_argument("label")
    add.add_argument("temp", help="temperature in Celsius, e.g. -18.5")
    add.add_argument("--at", required=True, help="reading time, UTC ISO")


def _register_calibration(leaves: Any) -> None:
    sub = group(leaves, "calibration", "sensor calibration programme")
    plan = leaf(sub, "plan", "set a sensor calibration plan", _calibration_plan)
    plan.add_argument("sensor")
    plan.add_argument(
        "--interval-days",
        type=int,
        required=True,
        help="days between calibrations, from the manufacturer guidance "
        "or site HACCP plan (required, no default)",
    )
    plan.add_argument(
        "--tolerance",
        required=True,
        help="error tolerance, Celsius, from the manufacturer guidance "
        "or site HACCP plan (required, no default)",
    )
    plan.add_argument("--provider", default="")
    plan.add_argument("--inactive", action="store_true", help="store the plan inactive")
    plan.add_argument("--note", default="")
    record = leaf(sub, "record", "record a calibration certificate", _calibration_record)
    record.add_argument("sensor")
    record.add_argument("--certificate", required=True)
    record.add_argument("--as-found", required=True, help="signed error before, Celsius")
    record.add_argument("--as-left", required=True, help="signed error after, Celsius")
    record.add_argument("--at", help="calibration time, UTC ISO (default now)")
    record.add_argument(
        "--tolerance",
        help="error tolerance, Celsius; overrides the stored plan, and is "
        "required when the sensor has no active plan (no default)",
    )
    record.add_argument(
        "--interval-days",
        type=int,
        help="days until the next calibration; overrides the stored plan, "
        "and is required when the sensor has no active plan (no default)",
    )
    record.add_argument("--provider", default="")
    record.add_argument("--note", default="")
    listing = leaf(sub, "list", "list calibration certificates", _calibration_list)
    listing.add_argument("--sensor")
    listing.add_argument("--limit", type=int, default=100)
