"""CLI registration for the quality group leaves.

Split from :mod:`frostline.commands_quality` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline.argsutil import add_pagination
from frostline.command_common import group, leaf
from frostline.commands_quality import (
    _action_add,
    _action_cancel,
    _action_complete,
    _action_list,
    _action_reject,
    _action_start,
    _action_verify,
    _checklist_add_item,
    _checklist_create,
    _checklist_list,
    _checklist_retire,
    _checklist_show,
    _inspection_cancel,
    _inspection_complete,
    _inspection_due,
    _inspection_list,
    _inspection_record,
    _inspection_schedule,
    _inspection_show,
    _inspection_start,
    _ncr_close,
    _ncr_contain,
    _ncr_list,
    _ncr_raise,
    _ncr_show,
    _ncr_void,
)


def _register_checklist(leaves: Any) -> None:
    sub = group(leaves, "checklist", "checklist templates")
    create = leaf(sub, "create", "create a checklist template", _checklist_create)
    create.add_argument("code")
    create.add_argument("name")
    create.add_argument("--description", default=None)
    add_item = leaf(sub, "add-item", "append an item to a checklist", _checklist_add_item)
    add_item.add_argument("code")
    add_item.add_argument("--prompt", required=True)
    add_item.add_argument("--type", default="boolean", choices=["boolean", "numeric"])
    add_item.add_argument("--min", default=None, help="minimum measured value, e.g. -25")
    add_item.add_argument("--max", default=None, help="maximum measured value, e.g. -18")
    add_item.add_argument("--unit", default=None, help="unit label, e.g. C or ppm")
    add_item.add_argument(
        "--severity",
        required=True,
        choices=["minor", "major", "critical"],
        help="site-defined severity raised when this item fails (no default)",
    )
    add_item.add_argument("--optional", action="store_true", help="item may be marked na")
    show = leaf(sub, "show", "show a checklist and its items", _checklist_show)
    show.add_argument("code")
    listing = leaf(sub, "list", "list checklists", _checklist_list)
    listing.add_argument("--status", default=None, choices=["active", "retired"])
    add_pagination(listing)
    retire = leaf(sub, "retire", "retire a checklist template", _checklist_retire)
    retire.add_argument("code")


def _register_inspection(leaves: Any) -> None:
    sub = group(leaves, "inspection", "scheduled inspections")
    schedule = leaf(sub, "schedule", "schedule an inspection", _inspection_schedule)
    schedule.add_argument("checklist", help="checklist code")
    schedule.add_argument("--date", required=True, help="scheduled date YYYY-MM-DD")
    schedule.add_argument("--chamber", default=None, help="chamber code")
    schedule.add_argument("--area", default=None, help="area name when not a chamber")
    schedule.add_argument("--assigned", default=None, help="who should run it")
    schedule.add_argument(
        "--every-days", type=int, default=None, help="repeat every N days (with --occurrences)"
    )
    schedule.add_argument("--occurrences", type=int, default=1)
    listing = leaf(sub, "list", "list inspections", _inspection_list)
    listing.add_argument(
        "--status", default=None, choices=["scheduled", "in_progress", "completed", "cancelled"]
    )
    listing.add_argument("--checklist", default=None)
    listing.add_argument("--chamber", default=None)
    listing.add_argument("--overdue-as-of", default=None, help="YYYY-MM-DD")
    add_pagination(listing)
    due = leaf(sub, "due", "inspections due soon or overdue", _inspection_due)
    due.add_argument("--within-days", type=int, default=7)
    due.add_argument("--as-of", default=None, help="YYYY-MM-DD")
    show = leaf(sub, "show", "show an inspection and its results", _inspection_show)
    show.add_argument("inspection_id", type=int)
    start = leaf(sub, "start", "start an inspection", _inspection_start)
    start.add_argument("inspection_id", type=int)
    record = leaf(sub, "record", "record one item outcome", _inspection_record)
    record.add_argument("inspection_id", type=int)
    record.add_argument("--item", type=int, required=True, help="item position")
    record.add_argument("--outcome", default=None, choices=["pass", "fail", "na"])
    record.add_argument("--measured", default=None, help="measured value, e.g. -19.5")
    record.add_argument("--observed", default=None, help="what was seen, as text")
    record.add_argument("--lot", default=None, help="lot id, code, or CUSTOMER:SKU:LOT")
    record.add_argument("--excursion", type=int, default=None, help="excursion id")
    record.add_argument("--note", default=None)
    complete = leaf(sub, "complete", "complete and raise NCRs for failures", _inspection_complete)
    complete.add_argument("inspection_id", type=int)
    complete.add_argument("--note", default=None)
    cancel = leaf(sub, "cancel", "cancel an inspection", _inspection_cancel)
    cancel.add_argument("inspection_id", type=int)
    cancel.add_argument("--note", default=None)


def _register_ncr(leaves: Any) -> None:
    sub = group(leaves, "ncr", "nonconformance records")
    raise_cmd = leaf(sub, "raise", "raise a nonconformance by hand", _ncr_raise)
    raise_cmd.add_argument("--title", required=True)
    raise_cmd.add_argument(
        "--severity",
        required=True,
        choices=["minor", "major", "critical"],
        help="site-defined severity for this nonconformance (no default)",
    )
    raise_cmd.add_argument("--description", default=None)
    raise_cmd.add_argument("--chamber", default=None)
    raise_cmd.add_argument("--lot", default=None)
    raise_cmd.add_argument("--excursion", type=int, default=None)
    listing = leaf(sub, "list", "list nonconformances", _ncr_list)
    listing.add_argument("--status", default=None, choices=["open", "contained", "closed", "void"])
    listing.add_argument(
        "--severity",
        default=None,
        choices=["minor", "major", "critical"],
        help="only this site-defined severity",
    )
    listing.add_argument("--chamber", default=None)
    add_pagination(listing)
    show = leaf(sub, "show", "show a nonconformance and its actions", _ncr_show)
    show.add_argument("ncr_id", type=int)
    contain = leaf(sub, "contain", "record immediate containment", _ncr_contain)
    contain.add_argument("ncr_id", type=int)
    contain.add_argument("--note", required=True)
    close = leaf(sub, "close", "close once actions are settled", _ncr_close)
    close.add_argument("ncr_id", type=int)
    close.add_argument("--note", required=True)
    void = leaf(sub, "void", "void one raised in error", _ncr_void)
    void.add_argument("ncr_id", type=int)
    void.add_argument("--reason", required=True)


def _register_action(leaves: Any) -> None:
    sub = group(leaves, "action", "corrective actions")
    add = leaf(sub, "add", "assign a corrective action", _action_add)
    add.add_argument("ncr_id", type=int)
    add.add_argument("--title", required=True)
    add.add_argument("--owner", required=True)
    add.add_argument("--due", required=True, help="due date YYYY-MM-DD")
    listing = leaf(sub, "list", "list corrective actions", _action_list)
    listing.add_argument(
        "--status",
        default=None,
        choices=["open", "in_progress", "awaiting_verification", "closed", "cancelled"],
    )
    listing.add_argument("--owner", default=None)
    listing.add_argument("--overdue-as-of", default=None, help="YYYY-MM-DD")
    add_pagination(listing)
    start = leaf(sub, "start", "start work on an action", _action_start)
    start.add_argument("action_id", type=int)
    complete = leaf(sub, "complete", "mark work done, awaiting verification", _action_complete)
    complete.add_argument("action_id", type=int)
    complete.add_argument("--note", required=True)
    verify = leaf(sub, "verify", "verify completed work and close", _action_verify)
    verify.add_argument("action_id", type=int)
    verify.add_argument("--note", required=True)
    reject = leaf(sub, "reject", "send back when verification fails", _action_reject)
    reject.add_argument("action_id", type=int)
    reject.add_argument("--note", required=True)
    cancel = leaf(sub, "cancel", "cancel an action", _action_cancel)
    cancel.add_argument("action_id", type=int)
    cancel.add_argument("--reason", required=True)
