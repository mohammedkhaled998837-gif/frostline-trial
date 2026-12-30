"""CLI leaf handlers for quality corrective actions.

Split from :mod:`frostline.commands_quality` (which owns the other
quality leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import quality, quality_actions
from frostline.command_common import emit_result


def _action_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        quality_actions.add_corrective_action(
            args.conn,
            args.ncr_id,
            title=args.title,
            owner=args.owner,
            due_date=args.due,
            actor=args.actor,
        ),
    )


def _action_list(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        quality.list_corrective_actions(
            args.conn,
            status=args.status,
            owner=args.owner,
            overdue_as_of=args.overdue_as_of,
            limit=args.limit,
        ),
    )


def _action_start(args: argparse.Namespace) -> int:
    return emit_result(
        args, quality_actions.start_corrective_action(args.conn, args.action_id, actor=args.actor)
    )


def _action_complete(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        quality_actions.complete_corrective_action(
            args.conn, args.action_id, note=args.note, actor=args.actor
        ),
    )


def _action_verify(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        quality_actions.verify_corrective_action(
            args.conn, args.action_id, note=args.note, actor=args.actor
        ),
    )


def _action_reject(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        quality_actions.reject_corrective_action(
            args.conn, args.action_id, note=args.note, actor=args.actor
        ),
    )


def _action_cancel(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        quality_actions.cancel_corrective_action(
            args.conn, args.action_id, reason=args.reason, actor=args.actor
        ),
    )
