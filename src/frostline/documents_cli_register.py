"""CLI registration for the documents group leaves.

Split from :mod:`frostline.commands_documents` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline import documents
from frostline.command_common import group, leaf, list_handler
from frostline.commands_documents import (
    DOCUMENT_COLUMNS,
    POLICY_COLUMNS,
    VERSION_COLUMNS,
    _ack,
    _ack_require,
    _approve,
    _create,
    _dispose,
    _hold,
    _obsolete,
    _policy_set,
    _release_hold,
    _report_acknowledgements,
    _report_disposition,
    _report_review_due,
    _report_summary,
    _return,
    _show,
    _submit,
    _update,
    _version_add,
)
from frostline.documents import DISPOSITION_ACTIONS, DISPOSITION_METHODS, DOCUMENT_STATUSES


def _register_register(leaves: Any) -> None:
    """Policy, register, and version leaves."""
    policy = group(leaves, "policy", "retention policy per category")
    policy_set = leaf(policy, "set", "set a category retention policy", _policy_set)
    policy_set.add_argument("category")
    policy_set.add_argument("--years", type=int, required=True, help="retention years")
    policy_set.add_argument(
        "--action",
        choices=DISPOSITION_ACTIONS,
        required=True,
        help="what happens at disposition, from the retention policy (no default)",
    )
    policy_set.add_argument("--description", default="")
    leaf(
        policy,
        "list",
        "list retention policies",
        list_handler(documents.list_retention_policies, POLICY_COLUMNS),
    )

    create = leaf(leaves, "create", "register a new document", _create)
    create.add_argument("title")
    create.add_argument("--category", required=True)
    create.add_argument("--owner", required=True)
    create.add_argument("--site", help="site code (default: all sites)")
    create.add_argument(
        "--review-months",
        type=int,
        default=12,
        help="months between reviews once approved (default: 12)",
    )
    create.add_argument("--summary", default="Initial version")

    list_leaf = leaf(
        leaves,
        "list",
        "list documents",
        list_handler(
            documents.list_documents,
            DOCUMENT_COLUMNS,
            filters=(
                ("status", "status"),
                ("category", "category"),
                ("site_code", "site"),
                ("owner", "owner"),
                ("limit", "limit"),
            ),
        ),
    )
    list_leaf.add_argument("--status", choices=DOCUMENT_STATUSES)
    list_leaf.add_argument("--category")
    list_leaf.add_argument("--site")
    list_leaf.add_argument("--owner")
    list_leaf.add_argument("--limit", type=int, default=200)

    show = leaf(leaves, "show", "show one document and its versions", _show)
    show.add_argument("number")

    update = leaf(leaves, "update", "edit a draft document", _update)
    update.add_argument("number")
    update.add_argument("--title")
    update.add_argument("--category")
    update.add_argument("--owner")
    update.add_argument("--site")
    update.add_argument("--clear-site", action="store_true")
    update.add_argument("--review-months", type=int)

    version = group(leaves, "version", "document versions")
    version_add = leaf(version, "add", "add a new version", _version_add)
    version_add.add_argument("number")
    version_add.add_argument("--summary", required=True)
    version_add.add_argument("--author")
    version_list = leaf(
        version,
        "list",
        "list versions of a document",
        list_handler(documents.list_versions, VERSION_COLUMNS, positional=("number",)),
    )
    version_list.add_argument("number")


def _register_workflow(leaves: Any) -> None:
    """Workflow, hold, disposition, and acknowledgement leaves."""
    submit = leaf(leaves, "submit", "submit a draft for review", _submit)
    submit.add_argument("number")

    return_leaf = leaf(leaves, "return", "return a document to draft", _return)
    return_leaf.add_argument("number")
    return_leaf.add_argument("--reason", default="")

    approve = leaf(leaves, "approve", "approve an in-review document", _approve)
    approve.add_argument("number")
    approve.add_argument("--by", required=True, help="approver name")
    approve.add_argument("--effective", help="effective date YYYY-MM-DD (default: today)")

    obsolete = leaf(leaves, "obsolete", "retire a document", _obsolete)
    obsolete.add_argument("number")
    obsolete.add_argument("--reason", required=True)
    obsolete.add_argument("--on", help="obsolete date YYYY-MM-DD (default: today)")

    hold = leaf(leaves, "hold", "place a legal hold", _hold)
    hold.add_argument("number")
    hold.add_argument("--reason", required=True)

    release = leaf(leaves, "release-hold", "release a legal hold", _release_hold)
    release.add_argument("number")
    release.add_argument("--reason", required=True)

    dispose = leaf(leaves, "dispose", "record final disposition", _dispose)
    dispose.add_argument("number")
    dispose.add_argument("--method", choices=DISPOSITION_METHODS, required=True)
    dispose.add_argument("--by", required=True, help="who disposed of it")
    dispose.add_argument("--on", help="disposed date YYYY-MM-DD (default: today)")

    ack_require = leaf(leaves, "ack-require", "require workers to acknowledge", _ack_require)
    ack_require.add_argument("number")
    ack_require.add_argument("workers", nargs="+", metavar="WORKER")

    ack = leaf(leaves, "ack", "acknowledge the current version", _ack)
    ack.add_argument("number")
    ack.add_argument("worker")


def _register_reports(leaves: Any) -> None:
    """Report leaves."""
    report = group(leaves, "report", "document register reports")
    review_due = leaf(report, "review-due", "reviews overdue or upcoming", _report_review_due)
    review_due.add_argument("--as-of", help="judge as of YYYY-MM-DD (default: today)")
    review_due.add_argument("--within-days", type=int, default=30)

    disposition = leaf(
        report, "disposition", "disposition due, held, and policy-less", _report_disposition
    )
    disposition.add_argument("--as-of", help="judge as of YYYY-MM-DD (default: today)")
    disposition.add_argument("--within-days", type=int, default=0)

    acks = leaf(report, "acknowledgements", "acknowledgement compliance", _report_acknowledgements)
    acks.add_argument("--number", help="one document only")
    acks.add_argument("--outstanding", action="store_true", help="only incomplete")

    leaf(report, "summary", "register counts by status and category", _report_summary)
