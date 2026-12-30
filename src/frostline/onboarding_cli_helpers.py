"""Onboarding CLI helpers: item-spec parsing and add handlers.

Split from :mod:`frostline.commands_onboarding` (which owns the
remaining leaf handlers and registration); everything here is
re-exported there so callers see one onboarding command module.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import onboarding
from frostline.command_common import emit_document
from frostline.errors import ValidationError

ITEM_COLUMNS = ["item_code", "label", "kind", "required", "requires_expiry"]
DOCUMENT_COLUMNS = ["item_code", "kind", "required", "status", "reference", "expires_at"]


def _parse_item(spec: str) -> dict[str, Any]:
    parts = spec.split(":")
    if len(parts) < 2 or len(parts) > 4:
        raise ValidationError(
            f"item spec must be CODE:KIND[:required|optional][:expiry], got {spec!r}"
        )
    code, kind = parts[0], parts[1]
    required = True
    requires_expiry = False
    for flag in parts[2:]:
        if flag == "required":
            required = True
        elif flag == "optional":
            required = False
        elif flag == "expiry":
            requires_expiry = True
        else:
            raise ValidationError(
                f"item spec {spec!r}: unknown flag {flag!r} "
                "(expected required, optional, or expiry)"
            )
    return {
        "item_code": code,
        "label": code.replace("-", " ").replace("_", " ").title(),
        "kind": kind,
        "required": required,
        "requires_expiry": requires_expiry,
    }


def _emit_case(args: argparse.Namespace, case: dict[str, Any]) -> int:
    return emit_document(
        args,
        case,
        exclude=("documents",),
        sections=(("Documents", "documents", DOCUMENT_COLUMNS),),
    )


def _template_add(args: argparse.Namespace) -> int:
    template = onboarding.create_template(
        args.conn,
        code=args.code,
        name=args.name,
        items=[_parse_item(spec) for spec in args.item or []],
        review_interval_days=args.review_days,
        note=args.note,
        actor=args.actor,
    )
    return emit_document(
        args, template, exclude=("items",), sections=(("Items", "items", ITEM_COLUMNS),)
    )


def _case_add_doc(args: argparse.Namespace) -> int:
    case = onboarding.add_document(
        args.conn,
        args.number,
        item_code=args.item_code,
        label=args.label,
        kind=args.kind,
        required=not args.optional,
        requires_expiry=args.expiry,
        actor=args.actor,
    )
    return _emit_case(args, case)
