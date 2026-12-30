"""CLI registration for the count-policies group leaves.

Split from :mod:`frostline.commands_count_policies` (which owns the
leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline.argsutil import add_pagination
from frostline.command_common import group, leaf
from frostline.commands_count_policies import (
    _activate,
    _amend,
    _cancel_item,
    _classify_locations,
    _classify_products,
    _create,
    _due,
    _generate,
    _list,
    _report_compliance,
    _report_variance,
    _retire,
    _schedule,
    _show,
    _tasks,
)


def _add_terms(parser: argparse.ArgumentParser, *, required: bool) -> None:
    parser.add_argument("--window-days", type=int, default=90 if required else None)
    parser.add_argument("--a-min-units", type=int, required=required, default=None)
    parser.add_argument("--b-min-units", type=int, required=required, default=None)
    parser.add_argument("--a-days", type=int, required=required, default=None)
    parser.add_argument("--b-days", type=int, required=required, default=None)
    parser.add_argument("--c-days", type=int, required=required, default=None)
    parser.add_argument(
        "--tolerance-bps",
        type=int,
        default=0 if required else None,
        help="variance tolerance in basis points of expected",
    )
    parser.add_argument(
        "--count-minutes",
        type=int,
        default=30 if required else None,
        help="planned minutes per count task",
    )


def _add_policy_scope(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--policy", default=None, help="policy code (default: the active policy)")
    parser.add_argument("--as-of", default=None, help="reference date YYYY-MM-DD")


def _register_count_policies(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    leaves = group(subparsers, "count-policies", "ABC cycle-count policies")

    create = leaf(leaves, "create", "create a draft count policy", _create)
    create.add_argument("code", help="policy code")
    create.add_argument("--name", required=True)
    _add_terms(create, required=True)
    create.add_argument("--note", default=None)

    listing = leaf(leaves, "list", "list count policies", _list)
    listing.add_argument("--status", default=None, choices=["draft", "active", "retired"])
    add_pagination(listing)

    show = leaf(leaves, "show", "show one count policy", _show)
    show.add_argument("code")

    amend = leaf(leaves, "amend", "amend a draft count policy", _amend)
    amend.add_argument("code")
    amend.add_argument("--name", default=None)
    _add_terms(amend, required=False)
    amend.add_argument("--note", default=None)

    activate = leaf(leaves, "activate", "activate a draft policy", _activate)
    activate.add_argument("code")

    retire = leaf(leaves, "retire", "retire a policy, cancelling open items", _retire)
    retire.add_argument("code")

    products = leaf(
        leaves,
        "classify-products",
        "ABC classes by product velocity",
        _classify_products,
    )
    _add_policy_scope(products)
    add_pagination(products, default_limit=200)

    locations = leaf(
        leaves,
        "classify-locations",
        "ABC classes and due dates by location",
        _classify_locations,
    )
    _add_policy_scope(locations)

    due = leaf(leaves, "due", "locations due for counting", _due)
    _add_policy_scope(due)
    due.add_argument("--horizon-days", type=int, default=0)

    generate = leaf(leaves, "generate", "schedule due locations", _generate)
    _add_policy_scope(generate)
    generate.add_argument("--horizon-days", type=int, default=0)

    schedule = leaf(leaves, "schedule", "list schedule items", _schedule)
    schedule.add_argument("--policy", default=None, help="policy code")
    schedule.add_argument(
        "--status",
        default=None,
        choices=["scheduled", "task_created", "completed", "cancelled"],
    )
    add_pagination(schedule, default_limit=200)

    cancel = leaf(leaves, "cancel-item", "cancel one open schedule item", _cancel_item)
    cancel.add_argument("item_id", type=int)

    tasks = leaf(leaves, "tasks", "raise labour tasks for scheduled counts", _tasks)
    _add_policy_scope(tasks)
    add_pagination(tasks)

    report = group(leaves, "report", "variance analytics and compliance")
    variance = leaf(
        report,
        "variance",
        "accuracy, tolerance and shrinkage for a period",
        _report_variance,
    )
    variance.add_argument("--from", dest="from_date", required=True, help="YYYY-MM-DD")
    variance.add_argument("--to", dest="to_date", required=True, help="YYYY-MM-DD")
    variance.add_argument("--policy", default=None, help="policy code")

    compliance = leaf(report, "compliance", "counted-on-schedule compliance", _report_compliance)
    _add_policy_scope(compliance)
    add_pagination(compliance)
