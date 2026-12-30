"""Claim lifecycle: submission, decision, payout, closure.

The path is ``draft -> submitted -> under_review -> approved`` (or
``partially_approved`` / ``denied``) ``-> paid -> closed``. Every
transition re-reads the claim inside the write transaction, so two
operators deciding the same claim cannot both succeed. Approval is
where the money rules bite: the approved amount may not exceed the
net claimed amount (claimed capped at the policy limit, minus the
snapshotted deductible), and approvals already held under the same
policy count against that limit, because the limit is aggregate.
Payouts accumulate in parts against the approved amount and may
never pass it; the claim becomes ``paid`` only at full payment.
``denied`` and ``closed`` are terminal and immutable.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.claims_common import (
    MAX_MONEY_CENTS,
    _audit,
    _claim_dict,
    _claim_row,
    _claimed_cents,
    _limit_held_cents,
    _net_claimed_cents,
    require_str,
)
from frostline.claims_schema import require_claims_schema
from frostline.errors import ConflictError, ValidationError
from frostline.timeutil import format_date, now_ts, parse_date, today_utc
from frostline.validation import optional_text, require_int_range, require_text


def approve_claim(
    conn: sqlite3.Connection,
    number: str,
    *,
    approved_cents: int | None = None,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Approve a claim in full (the net claimed amount) or in part.

    The deductible has already been applied to reach the net amount,
    so approving the net amount is a full approval. A smaller amount
    is a partial approval; anything above the net amount, or above
    what remains of the aggregate policy limit, is refused.
    """
    require_claims_schema(conn)
    with db.transaction(conn):
        claim = _transition(conn, number, allowed=("submitted", "under_review"), action="approved")
        claimed = _claimed_cents(conn, int(claim["id"]))
        net = _net_claimed_cents(
            claimed, int(claim["deductible_cents"]), int(claim["policy_limit_cents"])
        )
        if net <= 0:
            raise ValidationError(
                f"claim {claim['number']} nets to zero after the "
                f"{claim['deductible_cents']} cent deductible; there is "
                "nothing to approve, deny it instead"
            )
        amount = (
            net
            if approved_cents is None
            else require_int_range(
                approved_cents, field="approved amount", minimum=1, maximum=MAX_MONEY_CENTS
            )
        )
        if amount > net:
            raise ValidationError(
                f"approved amount {amount} exceeds the net claimed amount {net} "
                f"(claimed {claimed}, deductible {claim['deductible_cents']}, "
                f"limit {claim['policy_limit_cents']})"
            )
        held = _limit_held_cents(conn, int(claim["policy_id"]), exclude=int(claim["id"]))
        remaining = int(claim["policy_limit_cents"]) - held
        if amount > remaining:
            raise ConflictError(
                f"approving {amount} would pass the aggregate limit of policy "
                f"{claim['policy_code']}: {held} already approved, "
                f"{remaining} remaining"
            )
        status = "approved" if amount == net else "partially_approved"
        _stamp(
            conn,
            int(claim["id"]),
            "status = ?, approved_cents = ?, decided_at = ?, decision_note = ?",
            (
                status,
                amount,
                now_ts(),
                optional_text(require_str(note, field="decision note"), field="decision note"),
            ),
        )
        _audit(
            conn,
            actor,
            "claims.claim.approve",
            "insurance_claim",
            claim["number"],
            {"approved_cents": amount, "net_claimed_cents": net, "status": status},
        )
        return _claim_dict(conn, _claim_row(conn, str(claim["number"])))


def deny_claim(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Deny a claim; its damage events are freed for a fresh filing."""
    require_claims_schema(conn)
    clean_reason = require_text(
        require_str(reason, field="denial reason"), field="denial reason", max_length=500
    )
    with db.transaction(conn):
        claim = _transition(conn, number, allowed=("submitted", "under_review"), action="denied")
        _stamp(
            conn,
            int(claim["id"]),
            "status = 'denied', decided_at = ?, decision_note = ?",
            (now_ts(), clean_reason),
        )
        _audit(
            conn,
            actor,
            "claims.claim.deny",
            "insurance_claim",
            claim["number"],
            {"reason": clean_reason},
        )
        return _claim_dict(conn, _claim_row(conn, str(claim["number"])))


def record_payout(
    conn: sqlite3.Connection,
    number: str,
    *,
    amount_cents: int,
    payout_date: str | None = None,
    reference: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Record money received from the insurer, in part or in full.

    Payouts accumulate against the approved amount and may never
    pass it. The claim turns ``paid`` only when the approved amount
    has arrived in full; until then it keeps its approval status
    with the outstanding balance visible.
    """
    require_claims_schema(conn)
    amount = require_int_range(
        amount_cents, field="payout amount", minimum=1, maximum=MAX_MONEY_CENTS
    )
    clean_reference = optional_text(
        require_str(reference, field="payout reference"), field="payout reference"
    )
    day = (
        parse_date(require_str(payout_date, field="payout date"), field="payout date")
        if payout_date
        else today_utc()
    )
    if day > today_utc():
        raise ValidationError(f"payout date {format_date(day)} is in the future")
    with db.transaction(conn):
        claim = _transition(
            conn,
            number,
            allowed=("approved", "partially_approved"),
            action="paid out",
        )
        total = int(claim["payout_cents"]) + amount
        if total > int(claim["approved_cents"]):
            raise ValidationError(
                f"payout of {amount} would bring claim {claim['number']} to "
                f"{total}, above the approved {claim['approved_cents']}"
            )
        settled = total == int(claim["approved_cents"])
        _stamp(
            conn,
            int(claim["id"]),
            "status = ?, payout_cents = ?, payout_date = ?, payout_reference = ?, paid_at = ?",
            (
                "paid" if settled else claim["status"],
                total,
                format_date(day),
                clean_reference or claim["payout_reference"],
                now_ts() if settled else claim["paid_at"],
            ),
        )
        _audit(
            conn,
            actor,
            "claims.claim.payout",
            "insurance_claim",
            claim["number"],
            {"amount_cents": amount, "payout_cents": total, "settled": settled},
        )
        return _claim_dict(conn, _claim_row(conn, str(claim["number"])))


def close_claim(
    conn: sqlite3.Connection, number: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Close a fully paid claim; the file becomes immutable history."""
    require_claims_schema(conn)
    with db.transaction(conn):
        claim = _transition(conn, number, allowed=("paid",), action="closed")
        _stamp(conn, int(claim["id"]), "status = 'closed', closed_at = ?", (now_ts(),))
        _audit(
            conn,
            actor,
            "claims.claim.close",
            "insurance_claim",
            claim["number"],
            {"payout_cents": int(claim["payout_cents"])},
        )
        return _claim_dict(conn, _claim_row(conn, str(claim["number"])))


# Intake (submission, review) and the shared transition/stamping
# helpers, re-exported so callers keep one import; defined in
# claims_lifecycle_intake.
from frostline.claims_lifecycle_intake import _stamp as _stamp  # noqa: E402, PLC0414
from frostline.claims_lifecycle_intake import _transition as _transition  # noqa: E402, PLC0414
from frostline.claims_lifecycle_intake import start_review as start_review  # noqa: E402, PLC0414
from frostline.claims_lifecycle_intake import submit_claim as submit_claim  # noqa: E402, PLC0414
