"""Policy leaf handlers for the claims command group.

Split from :mod:`frostline.commands_claims` (which owns the claim,
line, evidence, and report handlers plus registration) so each module
stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import claims, claims_reports
from frostline.command_common import emit_result, emit_rows
from frostline.money import parse_cents

POLICY_COLUMNS = [
    "code",
    "insurer",
    "coverage_kind",
    "deductible_cents",
    "limit_cents",
    "valid_from",
    "valid_to",
    "status",
]


def _policy_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        claims.create_policy(
            args.conn,
            code=args.code,
            insurer=args.insurer,
            coverage_kind=args.coverage_kind,
            deductible_cents=parse_cents(args.deductible, field="deductible"),
            limit_cents=parse_cents(args.limit, field="limit"),
            valid_from=args.valid_from,
            valid_to=args.valid_to,
            note=args.note,
            actor=args.actor,
        ),
    )


def _policy_list(args: argparse.Namespace) -> int:
    rows = claims_reports.list_policies(args.conn, status=args.status, limit=args.limit)
    return emit_rows(args, rows, POLICY_COLUMNS)


def _policy_show(args: argparse.Namespace) -> int:
    return emit_result(args, claims.get_policy(args.conn, args.code))


def _policy_update(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        claims.update_policy(
            args.conn,
            args.code,
            insurer=args.insurer,
            deductible_cents=(
                parse_cents(args.deductible, field="deductible")
                if args.deductible is not None
                else None
            ),
            limit_cents=(
                parse_cents(args.limit, field="limit") if args.limit is not None else None
            ),
            note=args.note,
            actor=args.actor,
        ),
    )


def _policy_cancel(args: argparse.Namespace) -> int:
    return emit_result(args, claims.cancel_policy(args.conn, args.code, actor=args.actor))
