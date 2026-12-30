"""Schedule and labour-task leaves for the count-policies CLI group.

Split from :mod:`frostline.commands_count_policies`, which re-exports
these names so registration and existing imports are unchanged.
"""

from __future__ import annotations

import argparse

from frostline import count_policies
from frostline.command_common import list_handler, report_handler
from frostline.command_scaffold import emit_result

SCHEDULE_COLUMNS = [
    "id",
    "policy_code",
    "location_code",
    "abc_class",
    "velocity_units",
    "due_date",
    "status",
    "labour_task_id",
]
CREATED_COLUMNS = [
    "schedule_item_id",
    "location_code",
    "abc_class",
    "velocity_units",
    "due_date",
    "days_overdue",
]
TASK_COLUMNS = [
    "schedule_item_id",
    "location_code",
    "abc_class",
    "due_date",
    "task_number",
    "priority",
    "planned_minutes",
]

_generate = report_handler(
    count_policies.generate_schedule,
    CREATED_COLUMNS,
    rows_key="created",
    filters=(
        ("policy_code", "policy"),
        ("as_of", "as_of"),
        ("horizon_days", "horizon_days"),
        ("actor", "actor"),
    ),
)

_schedule = list_handler(
    count_policies.list_schedule,
    SCHEDULE_COLUMNS,
    (("policy_code", "policy"), ("status", "status"), ("limit", "limit")),
)


def _cancel_item(args: argparse.Namespace) -> int:
    payload = count_policies.cancel_schedule_item(args.conn, args.item_id, actor=args.actor)
    return emit_result(args, payload)


_tasks = report_handler(
    count_policies.create_count_tasks,
    TASK_COLUMNS,
    rows_key="tasks",
    filters=(
        ("policy_code", "policy"),
        ("as_of", "as_of"),
        ("limit", "limit"),
        ("actor", "actor"),
    ),
)
