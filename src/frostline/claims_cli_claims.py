"""Claim leaf handlers for the claims command group.

Split from :mod:`frostline.commands_claims` (which owns the line,
evidence, and report handlers plus registration) so each module
stays reviewable; the names here are re-exported there.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import claims, claims_reports
from frostline.command_common import emit_document, emit_rows
from frostline.money import parse_cents

CLAIM_COLUMNS = [
    "number",
    "policy_code",
    "cause",
    "status",
    "incident_start_at",
    "claimed_cents",
    "approved_cents",
    "payout_cents",
]
LINE_COLUMNS = [
    "id",
    "damage_event_id",
    "lot_code",
    "qty_units",
    "unit_value_cents",
    "line_total_cents",
]
EVIDENCE_COLUMNS = ["id", "kind", "reference", "note"]


def _claim_result(args: argparse.Namespace, payload: dict[str, Any]) -> int:
    return emit_document(
        args,
        payload,
        exclude=("lines", "evidence"),
        sections=(
            ("Lines", "lines", LINE_COLUMNS),
            ("Evidence", "evidence", EVIDENCE_COLUMNS),
        ),
    )


def _claim_create(args: argparse.Namespace) -> int:
    return _claim_result(
        args,
        claims.create_claim(
            args.conn,
            policy_code=args.policy,
            cause=args.cause,
            incident_start_at=args.incident_start,
            incident_end_at=args.incident_end,
            description=args.description,
            actor=args.actor,
        ),
    )


def _claim_list(args: argparse.Namespace) -> int:
    rows = claims_reports.list_claims(
        args.conn,
        status=args.status,
        cause=args.cause,
        policy_code=args.policy,
        since=args.since,
        until=args.until,
        limit=args.limit,
    )
    return emit_rows(args, rows, CLAIM_COLUMNS)


def _claim_show(args: argparse.Namespace) -> int:
    return _claim_result(args, claims.get_claim(args.conn, args.number))


def _claim_submit(args: argparse.Namespace) -> int:
    return _claim_result(args, claims.submit_claim(args.conn, args.number, actor=args.actor))


def _claim_review(args: argparse.Namespace) -> int:
    return _claim_result(args, claims.start_review(args.conn, args.number, actor=args.actor))


def _claim_approve(args: argparse.Namespace) -> int:
    return _claim_result(
        args,
        claims.approve_claim(
            args.conn,
            args.number,
            approved_cents=(
                parse_cents(args.amount, field="approved amount")
                if args.amount is not None
                else None
            ),
            note=args.note,
            actor=args.actor,
        ),
    )


def _claim_deny(args: argparse.Namespace) -> int:
    return _claim_result(
        args, claims.deny_claim(args.conn, args.number, reason=args.reason, actor=args.actor)
    )


def _claim_payout(args: argparse.Namespace) -> int:
    return _claim_result(
        args,
        claims.record_payout(
            args.conn,
            args.number,
            amount_cents=parse_cents(args.amount, field="payout amount"),
            payout_date=args.date,
            reference=args.reference,
            actor=args.actor,
        ),
    )


def _claim_close(args: argparse.Namespace) -> int:
    return _claim_result(args, claims.close_claim(args.conn, args.number, actor=args.actor))
