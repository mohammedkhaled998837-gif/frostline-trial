"""CLI group: incidents (incident management and CAPA).

Examples:
    frostline incidents create temperature "Freezer FZ-01 warmed to -9C" \\
        --severity high --chamber FZ-01 --reported-by sam \\
        --containment "Stock moved to FZ-02"
    frostline incidents investigate INC-2026-0001
    frostline incidents root-cause INC-2026-0001 \\
        --text "Door seal torn; alarm muted during loading"
    frostline incidents action add INC-2026-0001 corrective \\
        "Replace door seal" --owner maintenance --due 2026-12-30
    frostline incidents action complete 1 --note "Seal replaced, leak test ok"
    frostline incidents verify INC-2026-0001
    frostline incidents effectiveness INC-2026-0001 pass \\
        --by qa-lead --note "Seven days in band, alarm tested"
    frostline incidents close INC-2026-0001
    frostline incidents report overdue
    frostline incidents report stats --from 2026-12-01 --to 2026-12-31

Closure is gated: root cause recorded, every CAPA action settled
with at least one completed, and a passed effectiveness check.
"""

from __future__ import annotations

from typing import Any

from frostline.command_common import group, leaf
from frostline.incidents_common import (
    ACTION_KINDS,
    ACTION_STATUSES,
    CATEGORIES,
    EFFECTIVENESS_RESULTS,
    SEVERITIES,
    STATUSES,
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "incidents", "incident management and CAPA")
    _register_lifecycle(leaves)
    _register_actions(leaves)
    report = group(leaves, "report", "overdue actions and incident statistics")
    overdue = leaf(report, "overdue", "CAPA actions past their due date", _report_overdue)
    overdue.add_argument("--as-of", help="age as of this date YYYY-MM-DD (default today UTC)")
    overdue.add_argument("--owner", help="only this action owner")
    stats = leaf(report, "stats", "incident counts by category/severity/status", _report_stats)
    stats.add_argument("--from", dest="period_from", required=True, help="period start YYYY-MM-DD")
    stats.add_argument("--to", dest="period_to", required=True, help="period end YYYY-MM-DD")


def _register_lifecycle(leaves: Any) -> None:
    _register_create_list(leaves)
    _register_investigation(leaves)


def _register_create_list(leaves: Any) -> None:
    create = leaf(leaves, "create", "report a new incident", _create)
    create.add_argument("category", choices=CATEGORIES)
    create.add_argument("title")
    create.add_argument("--severity", choices=SEVERITIES, default="medium")
    create.add_argument("--description", default="")
    create.add_argument("--site", help="site code where it happened")
    create.add_argument("--chamber", help="chamber code where it happened")
    create.add_argument("--reported-by", default="")
    create.add_argument("--occurred-at", help="when it happened, UTC ISO (default: reported at)")
    create.add_argument("--reported-at", help="when it was reported, UTC ISO (default: now)")
    create.add_argument("--containment", default="", help="immediate containment measure")
    create.add_argument("--excursion-ref", default="", help="related excursion reference (text)")
    create.add_argument("--claim-ref", default="", help="related claim reference (text)")
    create.add_argument("--work-order-ref", default="", help="related work order reference (text)")
    listing = leaf(leaves, "list", "list incidents", _list)
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--category", choices=CATEGORIES)
    listing.add_argument("--severity", choices=SEVERITIES)
    listing.add_argument("--site")
    listing.add_argument("--chamber")
    listing.add_argument("--search", help="match number, title, or description")
    listing.add_argument("--limit", type=int, default=100)
    show = leaf(leaves, "show", "show an incident with timeline and actions", _show)
    show.add_argument("number")


def _register_investigation(leaves: Any) -> None:
    investigate = leaf(leaves, "investigate", "start investigating an open incident", _investigate)
    investigate.add_argument("number")
    containment = leaf(leaves, "containment", "record the containment measure", _containment)
    containment.add_argument("number")
    containment.add_argument("--text", required=True)
    root_cause = leaf(leaves, "root-cause", "record the root cause", _root_cause)
    root_cause.add_argument("number")
    root_cause.add_argument("--text", required=True)
    link = leaf(leaves, "link", "link excursion/claim/work-order references", _link)
    link.add_argument("number")
    link.add_argument("--excursion-ref", help="excursion reference (empty clears)")
    link.add_argument("--claim-ref", help="claim reference (empty clears)")
    link.add_argument("--work-order-ref", help="work order reference (empty clears)")
    timeline = group(leaves, "timeline", "incident timeline notes")
    add = leaf(timeline, "add", "append a note to the timeline", _timeline_add)
    add.add_argument("number")
    add.add_argument("body")
    add.add_argument("--author", default="")
    add.add_argument("--at", help="entry time, UTC ISO (default: now)")
    verify = leaf(
        leaves,
        "verify",
        "mark actions settled, awaiting effectiveness verification",
        _verify,
    )
    verify.add_argument("number")
    effectiveness = leaf(
        leaves,
        "effectiveness",
        "record the effectiveness check (pass/fail)",
        _effectiveness,
    )
    effectiveness.add_argument("number")
    effectiveness.add_argument("result", choices=EFFECTIVENESS_RESULTS)
    effectiveness.add_argument("--note", default="")
    effectiveness.add_argument("--by", default="", help="who checked effectiveness")
    effectiveness.add_argument("--at", help="check time, UTC ISO (default: now)")
    close = leaf(leaves, "close", "close after a passed effectiveness check", _close)
    close.add_argument("number")
    close.add_argument("--note", default="")
    cancel = leaf(leaves, "cancel", "cancel an open or investigating incident", _cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason", required=True)


def _register_actions(leaves: Any) -> None:
    sub = group(leaves, "action", "corrective and preventive actions")
    add = leaf(sub, "add", "add a CAPA action", _action_add)
    add.add_argument("number")
    add.add_argument("kind", choices=ACTION_KINDS)
    add.add_argument("description")
    add.add_argument("--owner", required=True)
    add.add_argument("--due", required=True, help="due date YYYY-MM-DD")
    listing = leaf(sub, "list", "list an incident's actions", _action_list)
    listing.add_argument("number")
    listing.add_argument("--status", choices=ACTION_STATUSES)
    start = leaf(sub, "start", "start an open action", _action_start)
    start.add_argument("action_id", type=int)
    complete = leaf(sub, "complete", "complete an action", _action_complete)
    complete.add_argument("action_id", type=int)
    complete.add_argument("--note", default="")
    complete.add_argument("--at", help="completion time, UTC ISO (default: now)")
    cancel = leaf(sub, "cancel", "cancel an action with a reason", _action_cancel)
    cancel.add_argument("action_id", type=int)
    cancel.add_argument("--reason", required=True)


# Leaf handlers and columns live in incidents_cli_handlers (split
# for size) and are re-exported here; the registration functions
# above resolve them at call time, after this import has run.
from frostline.incidents_cli_handlers import (  # noqa: E402, F401
    ACTION_COLUMNS,
    INCIDENT_COLUMNS,
    OVERDUE_COLUMNS,
    TIMELINE_COLUMNS,
    _action_add,
    _action_cancel,
    _action_complete,
    _action_list,
    _action_start,
    _cancel,
    _close,
    _containment,
    _create,
    _effectiveness,
    _investigate,
    _link,
    _list,
    _report_overdue,
    _report_stats,
    _root_cause,
    _show,
    _timeline_add,
    _verify,
)
