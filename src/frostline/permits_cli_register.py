"""CLI registration for the permits group leaves.

Split from :mod:`frostline.commands_permits` (which owns the permit
lifecycle handlers) so each module stays reviewable. The hazard,
control, and isolation checklist handlers live here with their leaf
registration.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import permits
from frostline.command_common import group, leaf
from frostline.commands_permits import (
    _accept,
    _cancel,
    _close,
    _emit_permit,
    _extend,
    _issue,
    _resume,
    _suspend,
)
from frostline.permits import ISOLATION_METHODS, RISK_LEVELS


def _hazard_add(args: argparse.Namespace) -> int:
    return _emit_permit(
        args,
        permits.add_hazard(
            args.conn,
            args.number,
            description=args.description,
            risk_level=args.risk,
            actor=args.actor,
        ),
    )


def _control_add(args: argparse.Namespace) -> int:
    return _emit_permit(
        args,
        permits.add_control(args.conn, args.number, description=args.description, actor=args.actor),
    )


def _control_confirm(args: argparse.Namespace) -> int:
    return _emit_permit(
        args,
        permits.confirm_control(
            args.conn,
            args.number,
            args.control_id,
            confirmed_by=args.by,
            at=args.at,
            actor=args.actor,
        ),
    )


def _isolation_add(args: argparse.Namespace) -> int:
    return _emit_permit(
        args,
        permits.add_isolation(
            args.conn,
            args.number,
            point=args.point,
            method=args.method,
            lock_reference=args.lock,
            actor=args.actor,
        ),
    )


def _isolation_apply(args: argparse.Namespace) -> int:
    return _emit_permit(
        args,
        permits.apply_isolation(
            args.conn,
            args.number,
            args.isolation_id,
            isolated_by=args.by,
            at=args.at,
            actor=args.actor,
        ),
    )


def _isolation_restore(args: argparse.Namespace) -> int:
    return _emit_permit(
        args,
        permits.restore_isolation(
            args.conn,
            args.number,
            args.isolation_id,
            restored_by=args.by,
            at=args.at,
            actor=args.actor,
        ),
    )


def _register_children(leaves: Any) -> None:
    hazard = group(leaves, "hazard", "hazards named on a draft permit")
    hazard_add = leaf(hazard, "add", "name one hazard", _hazard_add)
    hazard_add.add_argument("number")
    hazard_add.add_argument("description")
    hazard_add.add_argument("--risk", choices=RISK_LEVELS, default="medium")
    control = group(leaves, "control", "control checklist on a draft permit")
    control_add = leaf(control, "add", "add one control", _control_add)
    control_add.add_argument("number")
    control_add.add_argument("description")
    control_confirm = leaf(control, "confirm", "confirm one control is in place", _control_confirm)
    control_confirm.add_argument("number")
    control_confirm.add_argument("control_id", type=int)
    control_confirm.add_argument("--by", required=True, help="who confirmed it")
    control_confirm.add_argument("--at", help="confirmation time, UTC ISO (default: now)")
    isolation = group(leaves, "isolation", "isolation points and lockout")
    isolation_add = leaf(isolation, "add", "name one isolation point", _isolation_add)
    isolation_add.add_argument("number")
    isolation_add.add_argument("point")
    isolation_add.add_argument("--method", choices=ISOLATION_METHODS, default="lockout")
    isolation_add.add_argument("--lock", default="", help="lock or tag reference")
    for name, help_text, handler in (
        ("apply", "record an isolation point made safe", _isolation_apply),
        ("restore", "record an isolation point restored", _isolation_restore),
    ):
        command = leaf(isolation, name, help_text, handler)
        command.add_argument("number")
        command.add_argument("isolation_id", type=int)
        command.add_argument("--by", required=True, help="who did it")
        command.add_argument("--at", help="time, UTC ISO (default: now)")


def _register_lifecycle(leaves: Any) -> None:
    issue = leaf(leaves, "issue", "issue a draft permit; holds the chamber", _issue)
    issue.add_argument("number")
    issue.add_argument("--at", help="issue time, UTC ISO (default: now)")
    accept = leaf(leaves, "accept", "acceptor accepts; work may start", _accept)
    accept.add_argument("number")
    accept.add_argument("--by", help="acceptor name (default: the named acceptor)")
    accept.add_argument("--at", help="acceptance time, UTC ISO (default: now)")
    suspend = leaf(leaves, "suspend", "suspend an active permit", _suspend)
    suspend.add_argument("number")
    suspend.add_argument("--reason", required=True)
    suspend.add_argument("--at", help="suspension time, UTC ISO (default: now)")
    resume = leaf(leaves, "resume", "resume a suspended permit", _resume)
    resume.add_argument("number")
    resume.add_argument("--at", help="resumption time, UTC ISO (default: now)")
    extend = leaf(leaves, "extend", "extend a live permit's validity", _extend)
    extend.add_argument("number")
    extend.add_argument("--until", required=True, help="new valid until, UTC ISO")
    extend.add_argument("--reason", required=True)
    close = leaf(leaves, "close", "close with the handback", _close)
    close.add_argument("number")
    close.add_argument("--handback", required=True, help="handback note")
    close.add_argument("--by", help="who hands back (default: the acceptor)")
    close.add_argument(
        "--restore-isolations",
        action="store_true",
        help="confirm every applied isolation restored in this handback",
    )
    close.add_argument("--at", help="closing time, UTC ISO (default: now)")
    cancel = leaf(leaves, "cancel", "cancel a draft or issued permit", _cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason", required=True)
