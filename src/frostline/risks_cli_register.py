"""CLI registration for the risks group leaves.

Split from :mod:`frostline.commands_risks` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline.command_common import group, leaf
from frostline.commands_risks import (
    _accept,
    _action_add,
    _action_cancel,
    _action_complete,
    _action_list,
    _action_start,
    _assess,
    _close,
    _control_add,
    _control_list,
    _control_retire,
    _create,
    _list,
    _monitor,
    _owner,
    _reopen,
    _report_heat_map,
    _report_overdue_actions,
    _report_overdue_reviews,
    _report_top,
    _review,
    _review_interval,
    _show,
    _treat,
)
from frostline.risks_common import (
    ACTION_STATUSES,
    BANDS,
    CATEGORIES,
    CONTROL_EFFECTIVENESS,
    CONTROL_KINDS,
    CONTROL_STATUSES,
    STATUSES,
)


def _register_register(leaves: Any) -> None:
    create = leaf(leaves, "create", "register a new risk", _create)
    create.add_argument("category", choices=CATEGORIES)
    create.add_argument("title")
    create.add_argument("--likelihood", type=int, required=True, help="inherent likelihood 1-5")
    create.add_argument("--impact", type=int, required=True, help="inherent impact 1-5")
    create.add_argument("--owner", required=True)
    create.add_argument("--description", default="")
    create.add_argument("--cause", default="")
    create.add_argument("--consequence", default="")
    create.add_argument("--site", help="site code the risk sits at")
    create.add_argument("--chamber", help="chamber code the risk sits at")
    create.add_argument("--identified-by", default="")
    create.add_argument("--identified-on", help="identification date YYYY-MM-DD (default today)")
    create.add_argument("--review-interval-days", type=int, default=90)
    listing = leaf(leaves, "list", "list risks, highest effective score first", _list)
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--category", choices=CATEGORIES)
    listing.add_argument("--owner")
    listing.add_argument("--site")
    listing.add_argument("--chamber")
    listing.add_argument("--band", choices=BANDS, help="effective score band")
    listing.add_argument("--min-score", type=int, help="minimum effective score 1-25")
    listing.add_argument("--search", help="match number, title, or description")
    listing.add_argument("--limit", type=int, default=100)
    show = leaf(leaves, "show", "show a risk with controls, actions, reviews", _show)
    show.add_argument("number")
    for name, handler, help_text in (
        ("assess", _assess, "first residual assessment, crediting controls"),
        ("review", _review, "periodic review: re-judge residual factors"),
    ):
        judge = leaf(leaves, name, help_text, handler)
        judge.add_argument("number")
        judge.add_argument("--likelihood", type=int, required=True, help="residual likelihood 1-5")
        judge.add_argument("--impact", type=int, required=True, help="residual impact 1-5")
        judge.add_argument("--by", default="", help="who assessed/reviewed")
        judge.add_argument("--note", default="")
        judge.add_argument("--on", help="assessment date YYYY-MM-DD (default today)")


def _register_controls_actions(leaves: Any) -> None:
    control = group(leaves, "control", "controls credited in the residual score")
    add = leaf(control, "add", "record a control", _control_add)
    add.add_argument("number")
    add.add_argument("description")
    add.add_argument("--kind", choices=CONTROL_KINDS, default="preventive")
    add.add_argument("--effectiveness", choices=CONTROL_EFFECTIVENESS, default="untested")
    add.add_argument("--status", choices=CONTROL_STATUSES, default="active")
    add.add_argument("--owner", default="")
    listing = leaf(control, "list", "list a risk's controls", _control_list)
    listing.add_argument("number")
    listing.add_argument("--status", choices=CONTROL_STATUSES)
    retire = leaf(control, "retire", "retire a control", _control_retire)
    retire.add_argument("control_id", type=int)
    action = group(leaves, "action", "treatment actions")
    add_action = leaf(action, "add", "add a treatment action", _action_add)
    add_action.add_argument("number")
    add_action.add_argument("description")
    add_action.add_argument("--owner", required=True)
    add_action.add_argument("--due", required=True, help="due date YYYY-MM-DD")
    add_action.add_argument("--target-likelihood", type=int, help="target likelihood 1-5")
    add_action.add_argument("--target-impact", type=int, help="target impact 1-5")
    list_actions = leaf(action, "list", "list a risk's treatment actions", _action_list)
    list_actions.add_argument("number")
    list_actions.add_argument("--status", choices=ACTION_STATUSES)
    start = leaf(action, "start", "start an open action", _action_start)
    start.add_argument("action_id", type=int)
    complete = leaf(action, "complete", "complete an action", _action_complete)
    complete.add_argument("action_id", type=int)
    complete.add_argument("--note", default="")
    complete.add_argument("--at", help="completion time, UTC ISO (default: now)")
    cancel = leaf(action, "cancel", "cancel an action with a reason", _action_cancel)
    cancel.add_argument("action_id", type=int)
    cancel.add_argument("--reason", required=True)


def _register_workflow(leaves: Any) -> None:
    treat = leaf(leaves, "treat", "start treatment (needs an open action)", _treat)
    treat.add_argument("number")
    monitor = leaf(leaves, "monitor", "start monitoring settled treatment", _monitor)
    monitor.add_argument("number")
    accept = leaf(leaves, "accept", "accept the residual score deliberately", _accept)
    accept.add_argument("number")
    accept.add_argument("--by", required=True, help="who accepts the risk")
    accept.add_argument("--note", required=True, help="why the residual score is acceptable")
    close = leaf(leaves, "close", "close a monitored or accepted risk", _close)
    close.add_argument("number")
    close.add_argument("--note", default="")
    reopen = leaf(leaves, "reopen", "reopen a closed or accepted risk", _reopen)
    reopen.add_argument("number")
    reopen.add_argument("--reason", required=True)
    owner = leaf(leaves, "owner", "reassign the risk owner", _owner)
    owner.add_argument("number")
    owner.add_argument("owner")
    interval = leaf(
        leaves, "review-interval", "change the review cadence in days", _review_interval
    )
    interval.add_argument("number")
    interval.add_argument("days", type=int)


def _register_report(leaves: Any) -> None:
    report = group(leaves, "report", "heat map, overdue reviews/actions, top risks")
    heat = leaf(report, "heat-map", "5x5 matrix counts by effective score", _report_heat_map)
    heat.add_argument("--site")
    heat.add_argument("--chamber")
    heat.add_argument("--category", choices=CATEGORIES)
    heat.add_argument("--include-closed", action="store_true", help="include closed risks")
    overdue = leaf(
        report, "overdue-reviews", "risks past their next review date", _report_overdue_reviews
    )
    overdue.add_argument("--as-of", help="age as of this date YYYY-MM-DD (default today UTC)")
    overdue.add_argument("--owner", help="only this risk owner")
    actions = leaf(
        report, "overdue-actions", "treatment actions past their due date", _report_overdue_actions
    )
    actions.add_argument("--as-of", help="age as of this date YYYY-MM-DD (default today UTC)")
    actions.add_argument("--owner", help="only this action owner")
    top = leaf(report, "top", "highest effective scores still carried", _report_top)
    top.add_argument("--limit", type=int, default=10)
