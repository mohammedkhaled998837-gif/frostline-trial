"""CLI group: scheduling (rota patterns, roster, swaps, time off).

Examples:
    frostline scheduling pattern create DAYS-4-4 "Four on, four off" \\
        --day work:06:00:600:30:picker --day work:06:00:600:30:picker \\
        --day work:06:00:600:30:picker --day work:06:00:600:30:picker \\
        --day rest --day rest --day rest --day rest
    frostline scheduling assign create W-01 DAYS-4-4 --from 2027-01-04
    frostline scheduling roster generate 1 --from 2027-01-04 --to 2027-01-31
    frostline scheduling swap request 12 19 --reason "school run"
    frostline scheduling swap approve SWP-2027-0001 --by supervisor
    frostline scheduling leave policy W-01 --kind annual \\
        --minutes-per-month 1000 --cap-minutes 12000
    frostline scheduling leave accrue --period 2027-01
    frostline scheduling leave request W-01 --kind annual \\
        --from 2027-02-01 --to 2027-02-05 --minutes 2400
    frostline scheduling leave approve LVE-2027-0001 --by supervisor
    frostline scheduling coverage set --weekday monday --start 06:00 \\
        --role picker --required 4
    frostline scheduling coverage report --from 2027-02-01 --to 2027-02-07

Pattern days are given in cycle order, one ``--day`` per day:
``rest`` or ``work:HH:MM:DURATION_MINUTES[:BREAK_MINUTES[:ROLE]]``.
Leave is requested in whole minutes; balances accrue monthly.
"""

from __future__ import annotations

from typing import Any

from frostline.command_common import group, leaf
from frostline.scheduling_cli_leave import register_coverage, register_leave
from frostline.scheduling_common import ASSIGNMENT_STATUSES, ENTRY_STATUSES, PATTERN_STATUSES
from frostline.scheduling_swaps import REQUEST_STATUSES


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "scheduling", "rota patterns, roster, swaps, and time off")
    _register_patterns(leaves)
    _register_assignments(leaves)
    _register_roster(leaves)
    _register_swaps(leaves)
    register_leave(leaves)
    register_coverage(leaves)


def _register_patterns(leaves: Any) -> None:
    pattern = group(leaves, "pattern", "rota pattern templates")
    create = leaf(pattern, "create", "create a rota pattern", _pattern_create)
    create.add_argument("code")
    create.add_argument("name")
    create.add_argument(
        "--day",
        action="append",
        required=True,
        help="one cycle day: rest or work:HH:MM:DURATION[:BREAK[:ROLE]]",
    )
    create.add_argument("--note", default="")
    listing = leaf(pattern, "list", "list rota patterns", _pattern_list)
    listing.add_argument("--status", choices=PATTERN_STATUSES)
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(pattern, "show", "show one rota pattern", _pattern_show)
    show.add_argument("code")
    retire = leaf(pattern, "retire", "retire a rota pattern", _pattern_retire)
    retire.add_argument("code")


def _register_assignments(leaves: Any) -> None:
    assign = group(leaves, "assign", "worker pattern assignments")
    create = leaf(assign, "create", "assign a worker to a pattern", _assign_create)
    create.add_argument("worker")
    create.add_argument("pattern")
    create.add_argument("--from", dest="period_from", required=True, help="anchor date YYYY-MM-DD")
    create.add_argument("--to", dest="period_to", help="last date YYYY-MM-DD")
    create.add_argument("--note", default="")
    listing = leaf(assign, "list", "list assignments", _assign_list)
    listing.add_argument("--worker")
    listing.add_argument("--status", choices=ASSIGNMENT_STATUSES)
    listing.add_argument("--limit", type=int, default=200)
    end = leaf(assign, "end", "end an assignment", _assign_end)
    end.add_argument("assignment_id", type=int)
    end.add_argument("--reason", default="")


def _register_roster(leaves: Any) -> None:
    roster = group(leaves, "roster", "explicit roster entries")
    generate = leaf(roster, "generate", "expand a pattern into roster entries", _roster_generate)
    generate.add_argument("assignment_id", type=int)
    generate.add_argument("--from", dest="period_from", required=True)
    generate.add_argument("--to", dest="period_to", required=True)
    add = leaf(roster, "add", "add one ad-hoc roster entry", _roster_add)
    add.add_argument("worker")
    add.add_argument("--date", required=True, help="work date YYYY-MM-DD")
    add.add_argument("--start", required=True, help="start time HH:MM UTC")
    add.add_argument("--duration", type=int, required=True, help="duration in minutes")
    add.add_argument("--break-minutes", type=int, default=0)
    add.add_argument("--role", default="")
    add.add_argument("--note", default="")
    listing = leaf(roster, "list", "list roster entries", _roster_list)
    listing.add_argument("--worker")
    listing.add_argument("--status", choices=ENTRY_STATUSES)
    listing.add_argument("--since", help="first work date YYYY-MM-DD")
    listing.add_argument("--until", help="last work date YYYY-MM-DD")
    listing.add_argument("--limit", type=int, default=500)
    show = leaf(roster, "show", "show one roster entry", _roster_show)
    show.add_argument("entry_id", type=int)
    cancel = leaf(roster, "cancel", "cancel one roster entry", _roster_cancel)
    cancel.add_argument("entry_id", type=int)
    cancel.add_argument("--reason", default="")


def _register_swaps(leaves: Any) -> None:
    swap = group(leaves, "swap", "shift swap requests")
    request = leaf(swap, "request", "request a swap of two entries", _swap_request)
    request.add_argument("entry_id", type=int)
    request.add_argument("other_entry_id", type=int)
    request.add_argument("--reason", default="")
    listing = leaf(swap, "list", "list swap requests", _swap_list)
    listing.add_argument("--status", choices=REQUEST_STATUSES)
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(swap, "show", "show one swap request", _swap_show)
    show.add_argument("number")
    for name, handler, help_text in (
        ("approve", _swap_approve, "approve a swap"),
        ("reject", _swap_reject, "reject a swap"),
    ):
        decide = leaf(swap, name, help_text, handler)
        decide.add_argument("number")
        decide.add_argument("--by", default="", help="who decided")
        decide.add_argument("--reason", default="")
    cancel = leaf(swap, "cancel", "withdraw a pending swap", _swap_cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason", default="")


# Leaf handlers and columns live in scheduling_cli_handlers (split
# for size) and are re-exported here; the registration functions
# above resolve them at call time, after this import has run.
from frostline.scheduling_cli_handlers import (  # noqa: E402, F401
    ASSIGNMENT_COLUMNS,
    DAY_COLUMNS,
    ENTRY_COLUMNS,
    PATTERN_COLUMNS,
    SWAP_COLUMNS,
    _assign_create,
    _assign_end,
    _assign_list,
    _parse_day,
    _pattern_create,
    _pattern_list,
    _pattern_retire,
    _pattern_show,
    _roster_add,
    _roster_cancel,
    _roster_generate,
    _roster_list,
    _roster_show,
    _swap_approve,
    _swap_cancel,
    _swap_list,
    _swap_reject,
    _swap_request,
    _swap_show,
)
