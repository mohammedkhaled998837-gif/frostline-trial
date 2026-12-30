"""Workflow leaves for the documents CLI group.

Review, approval, obsolescence, legal holds, disposition, and
acknowledgements. Split from :mod:`frostline.commands_documents`,
which re-exports these names so registration and existing imports
are unchanged.
"""

from __future__ import annotations

import argparse

from frostline import documents
from frostline.command_scaffold import emit_result


def _submit(args: argparse.Namespace) -> int:
    return emit_result(args, documents.submit_for_review(args.conn, args.number, actor=args.actor))


def _return(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.return_to_draft(args.conn, args.number, reason=args.reason, actor=args.actor),
    )


def _approve(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.approve_document(
            args.conn,
            args.number,
            approved_by=args.by,
            effective_date=args.effective,
            actor=args.actor,
        ),
    )


def _obsolete(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.make_obsolete(
            args.conn,
            args.number,
            reason=args.reason,
            on_date=args.on,
            actor=args.actor,
        ),
    )


def _hold(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.place_legal_hold(args.conn, args.number, reason=args.reason, actor=args.actor),
    )


def _release_hold(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.release_legal_hold(args.conn, args.number, reason=args.reason, actor=args.actor),
    )


def _dispose(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.dispose_document(
            args.conn,
            args.number,
            method=args.method,
            disposed_by=args.by,
            on_date=args.on,
            actor=args.actor,
        ),
    )


def _ack_require(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.require_acknowledgements(
            args.conn, args.number, worker_codes=args.workers, actor=args.actor
        ),
    )


def _ack(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        documents.acknowledge(args.conn, args.number, worker_code=args.worker, actor=args.actor),
    )
