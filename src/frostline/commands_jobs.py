"""CLI group: scheduled jobs registry.

Examples:
    frostline jobs create "nightly backup" --command "backup --full" --interval 1440
    frostline jobs due
    frostline jobs mark-run "nightly backup" --duration 312
    frostline jobs mark-run "expiry sweep" --failure --note "chamber offline"
    frostline jobs runs --status failure

Frostline never runs the command label itself: an operator script
polls ``due``, runs the work, and marks the outcome. ``mark-run``
exits 0 once the run is ledgered, success or failure alike -- the
status is data for the ledger, not this command's own verdict.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import jobs
from frostline.command_common import (
    STATUS_PAGE_FILTERS,
    emit_result,
    emit_rows,
    group,
    leaf,
    list_handler,
    register_enabled_list_leaf,
    result_handler,
)

_JOB_COLUMNS = [
    "name",
    "enabled",
    "interval_minutes",
    "command_label",
    "next_run_at",
    "last_status",
    "consecutive_failures",
]
_DUE_COLUMNS = ["name", "command_label", "next_run_at", "overdue_seconds", "missed_intervals"]
_RUN_COLUMNS = ["id", "job_name", "status", "started_at", "finished_at", "duration_seconds"]


def _mark_run(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        jobs.mark_run(
            args.conn,
            args.name,
            status="failure" if args.failure else "success",
            started_at=args.started_at,
            finished_at=args.finished_at,
            duration_seconds=args.duration,
            manual=args.manual,
            note=args.note or "",
            at=args.at,
            actor=args.actor,
        ),
    )


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "jobs", "scheduled jobs registry")
    create = leaf(
        leaves,
        "create",
        "register a job",
        result_handler(
            jobs.create_job,
            (
                ("command_label", "command"),
                ("interval_minutes", "interval"),
                ("description", "description"),
                ("enabled", "enabled"),
                ("start_at", "start_at"),
                ("at", "at"),
            ),
            positional=("name",),
            empty_defaults=("description",),
        ),
    )
    create.add_argument("name", help="job name, e.g. 'nightly backup'")
    create.add_argument("--command", required=True, help="what the operator script runs")
    create.add_argument("--interval", type=int, required=True, help="interval in minutes")
    create.add_argument("--description")
    create.add_argument(
        "--disabled", dest="enabled", action="store_false", help="register disabled"
    )
    create.add_argument("--start-at", help="first due moment, UTC ISO (default: one interval out)")
    create.add_argument("--at", help="creation moment, UTC ISO (default: now)")
    register_enabled_list_leaf(leaves, "list jobs", jobs.list_jobs, _JOB_COLUMNS)
    show = leaf(
        leaves,
        "show",
        "show one job",
        result_handler(jobs.get_job, positional=("name",), actor=False),
    )
    show.add_argument("name")
    update = leaf(
        leaves,
        "update",
        "change a job's label, interval, or description",
        result_handler(
            jobs.update_job,
            (
                ("command_label", "command"),
                ("interval_minutes", "interval"),
                ("description", "description"),
                ("at", "at"),
            ),
            positional=("name",),
        ),
    )
    update.add_argument("name")
    update.add_argument("--command", help="what the operator script runs")
    update.add_argument("--interval", type=int, help="interval in minutes")
    update.add_argument("--description")
    update.add_argument("--at", help="judgement moment, UTC ISO (default: now)")
    for verb, service, help_text in (
        ("enable", jobs.enable_job, "enable a job, skipping missed moments"),
        ("disable", jobs.disable_job, "disable a job; schedule and ledger stay"),
    ):
        toggle = leaf(
            leaves,
            verb,
            help_text,
            result_handler(service, (("at", "at"),), positional=("name",)),
        )
        toggle.add_argument("name")
        toggle.add_argument("--at", help="judgement moment, UTC ISO (default: now)")
    due = leaf(
        leaves,
        "due",
        "jobs whose moment has arrived, most overdue first",
        lambda args: emit_rows(
            args, jobs.due_jobs(args.conn, at=args.at, limit=args.limit), _DUE_COLUMNS
        ),
    )
    due.add_argument("--at", help="judgement moment, UTC ISO (default: now)")
    due.add_argument("--limit", type=int, default=200)
    mark = leaf(leaves, "mark-run", "ledger a run and advance the schedule", _mark_run)
    mark.add_argument("name")
    outcome = mark.add_mutually_exclusive_group()
    outcome.add_argument(
        "--success", dest="failure", action="store_false", default=False, help="the run succeeded"
    )
    outcome.add_argument("--failure", dest="failure", action="store_true", help="the run failed")
    mark.add_argument("--started-at", help="run start, UTC ISO")
    mark.add_argument("--finished-at", help="run finish, UTC ISO")
    mark.add_argument("--duration", type=int, help="run duration in seconds")
    mark.add_argument("--manual", action="store_true", help="early operator run, before due")
    mark.add_argument("--note", help="free-text note, e.g. the failure reason")
    mark.add_argument("--at", help="judgement moment, UTC ISO (default: now)")
    runs = leaf(
        leaves,
        "runs",
        "run ledger, newest first",
        list_handler(
            jobs.list_runs,
            _RUN_COLUMNS,
            filters=(("name", "name"), *STATUS_PAGE_FILTERS),
        ),
    )
    runs.add_argument("--name", help="only this job's runs")
    runs.add_argument("--status", choices=list(jobs.RUN_STATUSES))
    runs.add_argument("--limit", type=int, default=200)
    runs.add_argument("--offset", type=int, default=0)
