"""Spoilage insurance policies and claims.

A temperature excursion or a dead compressor turns stored cases into
a write-off; this module is the paperwork that turns the write-off
back into money. A policy covers one cause family over a validity
window. A claim is filed against a policy for one incident window,
its lines declare the value of the damaged units (linked to the
damage events and lots that prove the loss), and evidence rows cite
the excursions and nonconformances behind the incident.

Money is exact integer cents throughout. The deductible is
snapshotted from the policy when the claim is created, and it is
applied before approval: the most an insurer can approve is the
claimed total capped at the policy limit, minus the deductible. The
limit is aggregate over the policy's life, so approvals already
granted on other claims reduce what a new approval may grant; a
denied claim releases both its damage events and its share of the
limit. Payouts may arrive in parts and accumulate against the
approved amount; the claim is ``paid`` only when the approved amount
has arrived in full, and ``closed`` (like ``denied``) is terminal.

A damage event may sit on only one live claim at a time. Filing the
same spoiled cases with two insurers, or twice with one, is exactly
the double recovery the guard exists to refuse; only a denial frees
the event for a fresh claim.

Claim line editing (``add_line``, ``remove_line``) lives in
``claims_lines`` and evidence citation (``add_evidence``) in
``claims_evidence``; both are re-exported below.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.claims_common import (
    COVERAGE_KINDS,
    _audit,
    _claim_dict,
    _claim_row,
    _next_number,
    _policy_row,
    require_str,
)
from frostline.claims_lifecycle import (
    approve_claim,
    close_claim,
    deny_claim,
    record_payout,
    start_review,
    submit_claim,
)
from frostline.claims_policies import (
    cancel_policy,
    create_policy,
    get_policy,
    update_policy,
)
from frostline.claims_schema import require_claims_schema
from frostline.errors import StateError, ValidationError
from frostline.timeutil import normalize_ts, now_ts
from frostline.validation import actor_name, optional_text, require_choice

__all__ = [
    "add_evidence",
    "add_line",
    "approve_claim",
    "cancel_policy",
    "close_claim",
    "create_claim",
    "create_policy",
    "deny_claim",
    "get_claim",
    "get_policy",
    "record_payout",
    "remove_line",
    "start_review",
    "submit_claim",
    "update_policy",
]


def create_claim(
    conn: sqlite3.Connection,
    *,
    policy_code: str,
    cause: str,
    incident_start_at: str,
    incident_end_at: str,
    description: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Open a draft claim; the incident must fall inside the policy window."""
    require_claims_schema(conn)
    clean_cause = require_choice(require_str(cause, field="cause"), COVERAGE_KINDS, field="cause")
    start = normalize_ts(
        require_str(incident_start_at, field="incident start"), field="incident start"
    )
    end = normalize_ts(require_str(incident_end_at, field="incident end"), field="incident end")
    if end < start:
        raise ValidationError(f"incident end {end} is before incident start {start}")
    if end > now_ts():
        raise ValidationError(
            f"incident end {end} is in the future; a claim covers a loss that has already happened"
        )
    with db.transaction(conn):
        policy = _policy_row(conn, policy_code)
        if policy["status"] != "active":
            raise StateError(f"policy {policy['code']} is cancelled; new claims cannot be filed")
        if clean_cause != policy["coverage_kind"]:
            raise ValidationError(
                f"policy {policy['code']} covers {policy['coverage_kind']} spoilage, "
                f"not {clean_cause}"
            )
        if start[:10] < policy["valid_from"] or end[:10] > policy["valid_to"]:
            raise ValidationError(
                f"incident {start} to {end} falls outside policy {policy['code']} "
                f"validity {policy['valid_from']} to {policy['valid_to']}"
            )
        number = _next_number(conn)
        stamp = now_ts()
        conn.execute(
            "INSERT INTO insurance_claims (number, policy_id, cause, "
            "incident_start_at, incident_end_at, description, deductible_cents, "
            "created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                number,
                int(policy["id"]),
                clean_cause,
                start,
                end,
                optional_text(require_str(description, field="description"), field="description"),
                int(policy["deductible_cents"]),
                actor_name(actor),
                stamp,
                stamp,
            ),
        )
        _audit(
            conn,
            actor,
            "claims.claim.create",
            "insurance_claim",
            number,
            {"policy": policy["code"], "cause": clean_cause},
        )
        return _claim_dict(conn, _claim_row(conn, number))


def get_claim(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    require_claims_schema(conn)
    return _claim_dict(conn, _claim_row(conn, number))


# Evidence citation lives in claims_evidence and claim line editing
# in claims_lines (split for size); re-exported here so existing
# ``frostline.claims`` imports work.
from frostline.claims_evidence import add_evidence  # noqa: E402
from frostline.claims_lines import _require_draft, add_line, remove_line  # noqa: E402,F401
