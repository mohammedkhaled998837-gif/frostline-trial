"""CLI leaves: scheduling time off, balances, and coverage.

Registered by ``commands_scheduling.register`` under the same
``scheduling`` group; split out only to keep each command module
under the size cap.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import scheduling_requests
from frostline.command_common import (
    document_handler,
    emit_result,
    group,
    leaf,
    list_handler,
    result_handler,
)
from frostline.scheduling_balances import LEAVE_KINDS
from frostline.scheduling_swaps import REQUEST_STATUSES

LEAVE_COLUMNS = [
    "number",
    "worker_code",
    "kind",
    "starts_on",
    "ends_on",
    "minutes",
    "status",
]
BALANCE_COLUMNS = [
    "worker_code",
    "kind",
    "balance_minutes",
    "accrued_minutes",
    "used_minutes",
    "enforce_balance",
]

_leave_request = result_handler(
    scheduling_requests.request_leave,
    [
        ("kind", "kind"),
        ("starts_on", "period_from"),
        ("ends_on", "period_to"),
        ("minutes", "minutes"),
        ("reason", "reason"),
    ],
    positional=("worker",),
)
_leave_list = list_handler(
    scheduling_requests.list_leave_requests,
    LEAVE_COLUMNS,
    [("worker_code", "worker"), ("status", "status"), ("kind", "kind"), ("limit", "limit")],
)
_leave_show = result_handler(
    scheduling_requests.get_leave_request, positional=("number",), actor=False
)
_leave_approve = result_handler(
    scheduling_requests.approve_leave,
    [("decided_by", "by"), ("reason", "reason")],
    positional=("number",),
)
_leave_reject = result_handler(
    scheduling_requests.reject_leave,
    [("decided_by", "by"), ("reason", "reason")],
    positional=("number",),
)
_leave_cancel = result_handler(
    scheduling_requests.cancel_leave, [("reason", "reason")], positional=("number",)
)
_balance_show = result_handler(
    scheduling_requests.leave_balance,
    [("kind", "kind")],
    positional=("worker",),
    actor=False,
)
_balance_list = list_handler(
    scheduling_requests.leave_balances,
    BALANCE_COLUMNS,
    [("kind", "kind"), ("limit", "limit")],
)
_balance_adjust = result_handler(
    scheduling_requests.adjust_leave_balance,
    [("kind", "kind"), ("minutes", "minutes"), ("note", "note")],
    positional=("worker",),
)


def _leave_policy(args: argparse.Namespace) -> int:
    enforce = None
    if args.enforce:
        enforce = True
    elif args.no_enforce:
        enforce = False
    return emit_result(
        args,
        scheduling_requests.set_leave_policy(
            args.conn,
            args.worker,
            kind=args.kind,
            minutes_per_month=args.minutes_per_month,
            cap_minutes=args.cap_minutes,
            enforce_balance=enforce,
            active=not args.inactive,
            actor=args.actor,
        ),
    )


_leave_accrue = document_handler(
    scheduling_requests.run_leave_accrual,
    [("period", "period")],
    actor=True,
    exclude=("credited", "skipped"),
    sections=(
        ("Credited", "credited", ["worker_code", "kind", "minutes", "balance_minutes"]),
        ("Skipped", "skipped", ["worker_code", "kind", "reason"]),
    ),
)


def register_leave(leaves: Any) -> None:
    leave = group(leaves, "leave", "time-off requests and balances")
    request = leaf(leave, "request", "request time off", _leave_request)
    request.add_argument("worker")
    request.add_argument("--kind", choices=LEAVE_KINDS, default="annual")
    request.add_argument("--from", dest="period_from", required=True)
    request.add_argument("--to", dest="period_to", required=True)
    request.add_argument("--minutes", type=int, required=True, help="leave amount in minutes")
    request.add_argument("--reason", default="")
    listing = leaf(leave, "list", "list leave requests", _leave_list)
    listing.add_argument("--worker")
    listing.add_argument("--status", choices=REQUEST_STATUSES)
    listing.add_argument("--kind", choices=LEAVE_KINDS)
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(leave, "show", "show one leave request", _leave_show)
    show.add_argument("number")
    for name, handler, help_text in (
        ("approve", _leave_approve, "approve leave"),
        ("reject", _leave_reject, "reject leave"),
    ):
        decide = leaf(leave, name, help_text, handler)
        decide.add_argument("number")
        decide.add_argument("--by", default="", help="who decided")
        decide.add_argument("--reason", default="")
    cancel = leaf(leave, "cancel", "cancel pending or approved leave", _leave_cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason", default="")
    balance = leaf(leave, "balance", "show one worker's leave balance", _balance_show)
    balance.add_argument("worker")
    balance.add_argument("--kind", choices=LEAVE_KINDS, default="annual")
    balances = leaf(leave, "balances", "list leave balances", _balance_list)
    balances.add_argument("--kind", choices=LEAVE_KINDS)
    balances.add_argument("--limit", type=int, default=500)
    adjust = leaf(leave, "adjust", "adjust a leave balance by signed minutes", _balance_adjust)
    adjust.add_argument("worker")
    adjust.add_argument("--kind", choices=LEAVE_KINDS, default="annual")
    adjust.add_argument("--minutes", type=int, required=True)
    adjust.add_argument("--note", default="")
    policy = leaf(leave, "policy", "set a worker's leave accrual policy", _leave_policy)
    policy.add_argument("worker")
    policy.add_argument("--kind", choices=LEAVE_KINDS, default="annual")
    policy.add_argument("--minutes-per-month", type=int, default=0)
    policy.add_argument("--cap-minutes", type=int, default=0, help="0 means uncapped")
    policy.add_argument("--enforce", action="store_true", help="enforce balance on approval")
    policy.add_argument("--no-enforce", action="store_true", help="do not enforce balance")
    policy.add_argument("--inactive", action="store_true", help="policy does not accrue")
    accrue = leaf(leave, "accrue", "run one month's leave accrual", _leave_accrue)
    accrue.add_argument("--period", help="accrual month YYYY-MM (default current UTC month)")


# Coverage leaves live in ``scheduling_leave_coverage`` (split for
# size); re-exported here so existing imports keep working.
from frostline.scheduling_leave_coverage import COVERAGE_COLUMNS as COVERAGE_COLUMNS  # noqa: E402, PLC0414
from frostline.scheduling_leave_coverage import REQUIREMENT_COLUMNS as REQUIREMENT_COLUMNS  # noqa: E402, PLC0414
from frostline.scheduling_leave_coverage import _coverage_conflicts as _coverage_conflicts  # noqa: E402, PLC0414
from frostline.scheduling_leave_coverage import _coverage_list as _coverage_list  # noqa: E402, PLC0414
from frostline.scheduling_leave_coverage import _coverage_report as _coverage_report  # noqa: E402, PLC0414
from frostline.scheduling_leave_coverage import _coverage_set as _coverage_set  # noqa: E402, PLC0414
from frostline.scheduling_leave_coverage import parse_clock as parse_clock  # noqa: E402, PLC0414
from frostline.scheduling_leave_coverage import register_coverage as register_coverage  # noqa: E402, PLC0414
