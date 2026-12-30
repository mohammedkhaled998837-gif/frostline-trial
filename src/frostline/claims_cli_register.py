"""CLI registration for the claims group leaves.

Split from :mod:`frostline.commands_claims` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline.claims_common import CLAIM_STATUSES, COVERAGE_KINDS, EVIDENCE_KINDS
from frostline.command_common import group, leaf
from frostline.commands_claims import (
    _claim_approve,
    _claim_close,
    _claim_create,
    _claim_deny,
    _claim_list,
    _claim_payout,
    _claim_review,
    _claim_show,
    _claim_submit,
    _evidence_add,
    _line_add,
    _line_remove,
    _policy_add,
    _policy_cancel,
    _policy_list,
    _policy_show,
    _policy_update,
    _report_cause,
    _report_recovery,
    _report_status,
    _report_utilization,
)


def _register_policies(leaves: Any) -> None:
    sub = group(leaves, "policy", "insurance policy registry")
    add = leaf(sub, "add", "register a spoilage policy", _policy_add)
    add.add_argument("code")
    add.add_argument("insurer")
    add.add_argument("coverage_kind", choices=COVERAGE_KINDS)
    add.add_argument("--deductible", default="0", help="deductible per claim, e.g. 500.00")
    add.add_argument("--limit", required=True, help="aggregate limit, e.g. 250000.00")
    add.add_argument("--valid-from", required=True, help="first covered date YYYY-MM-DD")
    add.add_argument("--valid-to", required=True, help="last covered date YYYY-MM-DD")
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list insurance policies", _policy_list)
    listing.add_argument("--status", choices=("active", "cancelled"))
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(sub, "show", "show an insurance policy", _policy_show)
    show.add_argument("code")
    update = leaf(sub, "update", "amend insurer, deductible, or limit", _policy_update)
    update.add_argument("code")
    update.add_argument("--insurer")
    update.add_argument("--deductible", help="new deductible, e.g. 750.00")
    update.add_argument("--limit", help="new aggregate limit, e.g. 300000.00")
    update.add_argument("--note")
    cancel = leaf(sub, "cancel", "cancel a policy for new claims", _policy_cancel)
    cancel.add_argument("code")


def _register_claims(leaves: Any) -> None:
    sub = group(leaves, "claim", "claim filing and lifecycle")
    create = leaf(sub, "create", "open a draft claim for one incident", _claim_create)
    create.add_argument("policy")
    create.add_argument("cause", choices=COVERAGE_KINDS)
    create.add_argument("incident_start", help="incident start, e.g. 2026-12-20T02:00:00Z")
    create.add_argument("incident_end", help="incident end, e.g. 2026-12-20T09:30:00Z")
    create.add_argument("--description", default="")
    listing = leaf(sub, "list", "list claims, newest incident first", _claim_list)
    listing.add_argument("--status", choices=CLAIM_STATUSES)
    listing.add_argument("--cause", choices=COVERAGE_KINDS)
    listing.add_argument("--policy")
    listing.add_argument("--since", help="incident start on/after YYYY-MM-DD")
    listing.add_argument("--until", help="incident start on/before YYYY-MM-DD")
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(sub, "show", "show a claim with lines and evidence", _claim_show)
    show.add_argument("number")
    for name, help_text, handler in (
        ("submit", "submit a draft claim to the insurer", _claim_submit),
        ("review", "mark a submitted claim under review", _claim_review),
        ("close", "close a fully paid claim", _claim_close),
    ):
        parser = leaf(sub, name, help_text, handler)
        parser.add_argument("number")
    approve = leaf(sub, "approve", "approve in full or in part", _claim_approve)
    approve.add_argument("number")
    approve.add_argument("--amount", help="approved amount; default is the full net claim")
    approve.add_argument("--note", default="")
    deny = leaf(sub, "deny", "deny a claim, freeing its damage events", _claim_deny)
    deny.add_argument("number")
    deny.add_argument("--reason", required=True)
    payout = leaf(sub, "payout", "record insurer money received", _claim_payout)
    payout.add_argument("number")
    payout.add_argument("amount", help="payout amount, e.g. 1720.00")
    payout.add_argument("--date", help="payout date YYYY-MM-DD (default today)")
    payout.add_argument("--reference", default="", help="wire or cheque reference")


def _register_lines(leaves: Any) -> None:
    line = group(leaves, "line", "declared loss lines on a draft claim")
    add = leaf(line, "add", "declare spoiled units at an exact unit value", _line_add)
    add.add_argument("number")
    add.add_argument("--qty", type=int, required=True, help="spoiled units")
    add.add_argument("--unit-value", required=True, help="declared value per unit, e.g. 18.50")
    add.add_argument("--damage-event", type=int, help="damage event id proving the loss")
    add.add_argument("--lot", type=int, help="lot id the units came from")
    add.add_argument("--note", default="")
    remove = leaf(line, "remove", "drop a line from a draft claim", _line_remove)
    remove.add_argument("number")
    remove.add_argument("line_id", type=int)


def _register_evidence(leaves: Any) -> None:
    evidence = group(leaves, "evidence", "excursion and nonconformance citations")
    cite = leaf(evidence, "add", "cite evidence on a claim", _evidence_add)
    cite.add_argument("number")
    cite.add_argument("kind", choices=EVIDENCE_KINDS)
    cite.add_argument("reference", help="excursion id, NCR number, or other reference")
    cite.add_argument("--note", default="")


def _register_reports(leaves: Any) -> None:
    report = group(leaves, "report", "claim recovery and policy utilization")
    leaf(report, "status", "claims and money by lifecycle status", _report_status)
    leaf(report, "cause", "claims and money by spoilage cause", _report_cause)
    leaf(report, "recovery", "portfolio claimed/approved/paid summary", _report_recovery)
    leaf(report, "utilization", "aggregate limit consumption per policy", _report_utilization)
