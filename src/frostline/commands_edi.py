"""CLI group: edi (940 inbound staging, apply, 945 advice).

Examples:
    frostline edi stage inbox/acme-940.edi
    frostline edi list --status staged
    frostline edi show 3
    frostline edi apply 3
    frostline edi ack ORD-1001 --out outbox/ord-1001-945.edi
    frostline edi report

Staging never creates orders: it records the file, its staged
orders, and a per-segment error report. ``apply`` creates draft
orders for the clean staged orders only. Re-staging the same
sender/control number is a conflict. The segment profile is
documented on :mod:`frostline.edi`.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from frostline import edi, edi_reports
from frostline.argsutil import add_pagination
from frostline.command_common import emit_document, emit_result, emit_rows, group, leaf
from frostline.errors import ValidationError
from frostline.render import emit

INTERCHANGE_COLUMNS = [
    "id",
    "sender_id",
    "control_number",
    "status",
    "order_count",
    "applied_count",
    "error_order_count",
    "error_count",
    "received_at",
]
ORDER_COLUMNS = [
    "id",
    "order_reference",
    "customer_code",
    "status",
    "error_count",
    "created_order_reference",
]
ERROR_COLUMNS = ["segment_index", "segment_tag", "message"]
ACK_COLUMNS = ["id", "order_reference", "receiver_id", "control_number", "generated_at"]


def _stage(args: argparse.Namespace) -> int:
    summary = edi.stage_940_file(args.conn, args.path, actor=args.actor)
    emit_document(
        args,
        summary,
        exclude=("orders", "envelope_errors"),
        sections=(
            ("Staged orders", "orders", ["reference", "customer_code", "status", "lines"]),
            ("Envelope errors", "envelope_errors", ERROR_COLUMNS),
        ),
    )
    return 1 if summary["error_count"] else 0


def _list(args: argparse.Namespace) -> int:
    rows = edi_reports.list_interchanges(
        args.conn, status=args.status, search=args.search, limit=args.limit, offset=args.offset
    )
    return emit_rows(args, rows, INTERCHANGE_COLUMNS)


def _show(args: argparse.Namespace) -> int:
    detail = edi_reports.get_interchange(args.conn, args.interchange_id)
    return emit_document(
        args,
        detail,
        exclude=("orders", "errors"),
        sections=(
            ("Staged orders", "orders", ORDER_COLUMNS),
            ("Segment errors", "errors", ERROR_COLUMNS),
        ),
    )


def _apply(args: argparse.Namespace) -> int:
    summary = edi.apply_interchange(args.conn, args.interchange_id, actor=args.actor)
    emit_result(args, summary)
    return 1 if summary["errors"] or summary["skipped_error_orders"] else 0


def _ack(args: argparse.Namespace) -> int:
    advice = edi_reports.generate_945(
        args.conn,
        args.reference,
        sender_id=args.sender,
        receiver_id=args.receiver,
        actor=args.actor,
    )
    if args.out:
        target = Path(args.out).expanduser()
        if target.is_symlink():
            raise ValidationError(f"945 output {target} is a symlink; refusing")
        if target.exists() and not target.is_file():
            raise ValidationError(f"945 output {target} exists and is not a file")
        try:
            if str(target.parent) not in ("", "."):
                target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(advice["text"]), encoding="utf-8", newline="")
        except OSError as exc:
            raise ValidationError(f"cannot write 945 advice to {target}: {exc}") from exc
        emit(
            {
                "path": args.out,
                "order_reference": advice["order_reference"],
                "control_number": advice["control_number"],
                "segment_count": advice["segment_count"],
            },
            as_json=args.json,
        )
    elif args.json:
        emit(advice, as_json=True)
    else:
        print(advice["text"], end="")
    return 0


def _acks(args: argparse.Namespace) -> int:
    rows = edi_reports.list_acknowledgements(
        args.conn, reference=args.reference, limit=args.limit, offset=args.offset
    )
    return emit_rows(args, rows, ACK_COLUMNS)


def _report(args: argparse.Namespace) -> int:
    return emit_result(args, edi_reports.edi_report(args.conn))


def register(subparsers: Any) -> None:
    """Register the ``edi`` command group."""
    leaves = group(subparsers, "edi", "EDI 940 inbound orders and 945 shipping advice")

    stage = leaf(leaves, "stage", "stage a 940 file (creates no orders)", _stage)
    stage.add_argument("path", help="940 EDI file")

    listing = leaf(leaves, "list", "list staged interchanges", _list)
    listing.add_argument("--status", choices=edi_reports.INTERCHANGE_STATUSES)
    listing.add_argument("--search", help="sender, control number, or source name")
    add_pagination(listing)

    show = leaf(leaves, "show", "show one interchange with segment errors", _show)
    show.add_argument("interchange_id", type=int)

    apply_parser = leaf(leaves, "apply", "create draft orders from clean staged orders", _apply)
    apply_parser.add_argument("interchange_id", type=int)

    ack = leaf(leaves, "ack", "generate a 945 shipping advice", _ack)
    ack.add_argument("reference", help="shipped order reference")
    ack.add_argument("--sender", default=edi_reports.DEFAULT_SENDER_ID)
    ack.add_argument("--receiver", help="receiver id (default: 940 sender or customer)")
    ack.add_argument("--out", help="write the 945 to this file instead of stdout")

    acks = leaf(leaves, "acks", "list generated 945 advices", _acks)
    acks.add_argument("--reference", help="only advices for this order")
    add_pagination(acks)

    leaf(leaves, "report", "EDI traffic summary", _report)
