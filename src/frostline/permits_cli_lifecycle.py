"""CLI handlers: permit lifecycle transitions.

Split from :mod:`frostline.commands_permits` (which owns permit
creation, listing, reports, and group registration) so each module
stays reviewable. The shared permit emitter and the issue-to-close
lifecycle handlers live here; ``commands_permits`` re-exports them
so existing callers see one permits CLI module.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import permits
from frostline.command_scaffold import emit_document

HAZARD_COLUMNS = ["id", "description", "risk_level"]
CONTROL_COLUMNS = ["id", "description", "confirmed_at", "confirmed_by"]
ISOLATION_COLUMNS = ["id", "point", "method", "lock_reference", "isolated_at", "restored_at"]
EVENT_COLUMNS = ["kind", "at", "actor_name", "note"]


def _emit_permit(args: argparse.Namespace, permit: dict[str, Any]) -> int:
    return emit_document(
        args,
        permit,
        exclude=("hazards", "controls", "isolations", "events"),
        sections=(
            ("Hazards", "hazards", HAZARD_COLUMNS),
            ("Controls", "controls", CONTROL_COLUMNS),
            ("Isolations", "isolations", ISOLATION_COLUMNS),
            ("Events", "events", EVENT_COLUMNS),
        ),
    )


def _issue(args: argparse.Namespace) -> int:
    return _emit_permit(
        args, permits.issue_permit(args.conn, args.number, at=args.at, actor=args.actor)
    )


def _accept(args: argparse.Namespace) -> int:
    return _emit_permit(
        args,
        permits.accept_permit(
            args.conn, args.number, accepted_by=args.by, at=args.at, actor=args.actor
        ),
    )


def _suspend(args: argparse.Namespace) -> int:
    return _emit_permit(
        args,
        permits.suspend_permit(
            args.conn, args.number, reason=args.reason, at=args.at, actor=args.actor
        ),
    )


def _resume(args: argparse.Namespace) -> int:
    return _emit_permit(
        args, permits.resume_permit(args.conn, args.number, at=args.at, actor=args.actor)
    )


def _extend(args: argparse.Namespace) -> int:
    return _emit_permit(
        args,
        permits.extend_validity(
            args.conn,
            args.number,
            valid_until=args.until,
            reason=args.reason,
            actor=args.actor,
        ),
    )


def _close(args: argparse.Namespace) -> int:
    return _emit_permit(
        args,
        permits.close_permit(
            args.conn,
            args.number,
            handback_note=args.handback,
            closed_by=args.by,
            restore_isolations=args.restore_isolations,
            at=args.at,
            actor=args.actor,
        ),
    )


def _cancel(args: argparse.Namespace) -> int:
    return _emit_permit(
        args, permits.cancel_permit(args.conn, args.number, reason=args.reason, actor=args.actor)
    )
