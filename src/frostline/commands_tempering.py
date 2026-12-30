"""CLI group: tempering (blast-freeze and tempering jobs).

Examples:
    frostline tempering schedule --kind blast_freeze --chamber BLAST-1 \\
        --target -18 --planned-minutes 240 --start-at 2026-12-26T06:00:00Z \\
        --rate-cents-per-unit-hour 12 --line ACME:PEAS:LOT-1:40
    frostline tempering schedule --kind temper --chamber CHILL-1 \\
        --target -2 --planned-minutes 720 --start-at 2026-12-26T06:00:00Z \\
        --line ACME:BEEF:LOT-9:25
    frostline tempering start JOB-2026-0001
    frostline tempering complete JOB-2026-0001 --achieved -19.5
    frostline tempering fail JOB-2026-0002 --reason "compressor trip"
    frostline tempering limit BLAST-1 --max-jobs 2
    frostline tempering report --from 2026-12-01 --to 2026-12-31
    frostline tempering bill-preview ACME --from 2026-12-01 --to 2026-12-31
    frostline tempering unbilled --customer ACME
    frostline tempering billed --invoice INV-2026-0001
    frostline tempering release INV-2026-0001 --reason "invoice voided"

A ``--line`` names a lot as ``CUSTOMER:SKU:LOT-CODE:UNITS`` and may
repeat. Temperatures are Celsius (``-18.5``) or exact milli-degrees
via the ``-milli`` variants; give exactly one of each pair.
"""

from __future__ import annotations

from typing import Any

from frostline import tempering_reports
from frostline.command_common import group, leaf, register_billing_leaves


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "tempering", "blast-freeze and tempering jobs")
    schedule = leaf(leaves, "schedule", "schedule a job, committing lot units", _schedule)
    schedule.add_argument("--kind", required=True, choices=tempering_reports.JOB_KINDS)
    schedule.add_argument("--chamber", required=True)
    schedule.add_argument("--target", help="target core temperature in Celsius, e.g. -18.5")
    schedule.add_argument("--target-milli", type=int, help="target core milli-degrees C")
    schedule.add_argument("--planned-minutes", type=int, required=True)
    schedule.add_argument("--start-at", required=True, help="scheduled start, ISO 8601 UTC")
    schedule.add_argument("--rate-cents-per-unit-hour", type=int, default=0)
    schedule.add_argument("--tolerance-milli", type=int, help="temper band half-width, milli-C")
    schedule.add_argument(
        "--line", action="append", required=True, help="CUSTOMER:SKU:LOT-CODE:UNITS"
    )
    schedule.add_argument("--note", default="")
    listing = leaf(leaves, "list", "list jobs", _list)
    listing.add_argument("--status", choices=tempering_reports.JOB_STATUSES)
    listing.add_argument("--kind", choices=tempering_reports.JOB_KINDS)
    listing.add_argument("--chamber")
    listing.add_argument("--customer")
    listing.add_argument("--open-only", action="store_true")
    listing.add_argument("--limit", type=int, default=100)
    show = leaf(leaves, "show", "show one job with its lines", _show)
    show.add_argument("number")
    start = leaf(leaves, "start", "start a scheduled job", _start)
    start.add_argument("number")
    start.add_argument("--at", help="start timestamp, ISO 8601 UTC")
    complete = leaf(leaves, "complete", "complete with measured core temperature", _complete)
    complete.add_argument("number")
    complete.add_argument("--achieved", help="achieved core temperature in Celsius")
    complete.add_argument("--achieved-milli", type=int, help="achieved core milli-degrees C")
    complete.add_argument("--at", help="finish timestamp, ISO 8601 UTC")
    fail = leaf(leaves, "fail", "fail a running job, holding its lots", _fail)
    fail.add_argument("number")
    fail.add_argument("--reason", required=True)
    fail.add_argument("--at", help="finish timestamp, ISO 8601 UTC")
    cancel = leaf(leaves, "cancel", "cancel a scheduled job", _cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason", default="")
    limit = leaf(leaves, "limit", "show or set a chamber's concurrent-job limit", _limit)
    limit.add_argument("chamber")
    limit.add_argument("--max-jobs", type=int, help="set the limit to this many running jobs")
    report = leaf(leaves, "report", "outcomes, utilization, and overdue jobs", _report)
    report.add_argument("--from", dest="period_from", required=True)
    report.add_argument("--to", dest="period_to", required=True)
    register_billing_leaves(
        leaves,
        preview=_bill_preview,
        unbilled=_unbilled,
        billed=_billed,
        release=_release,
        preview_help="completed jobs the next invoice would charge",
        unbilled_help="completed charged jobs not yet invoiced",
        billed_help="jobs claimed by invoices",
        release_help="release a void invoice's jobs for rebilling",
    )


# Leaf handlers and columns live in tempering_cli_handlers (split
# for size) and are re-exported here; the registration function
# above resolves them at call time, after this import has run.
from frostline.tempering_cli_handlers import (  # noqa: E402, F401
    _JOB_COLUMNS,
    _bill_preview,
    _billed,
    _cancel,
    _complete,
    _fail,
    _limit,
    _list,
    _parse_line,
    _release,
    _report,
    _schedule,
    _show,
    _start,
    _temp_arg,
    _unbilled,
)
