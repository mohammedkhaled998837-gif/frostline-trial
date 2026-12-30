"""CLI group: recall (lot recall management).

Examples:
    frostline recall open ACME SKU-1 --reason "listeria test positive" \\
        --severity critical --lot LOT-1 --lot LOT-2
    frostline recall open ACME SKU-1 --reason "label error" \\
        --expiry-from 2027-01-01 --expiry-to 2027-03-31
    frostline recall contain REC-2026-0001
    frostline recall notify REC-2026-0001
    frostline recall recover REC-2026-0001 ACME ORD-1001 LOT-1 returned 8 \\
        --reference RMA-2026-0003
    frostline recall close REC-2026-0001 \\
        --write-off-reason "customer confirmed consumption before notice"
    frostline recall report REC-2026-0001 --notifications
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import recall, recall_recovery
from frostline.command_common import emit_document, group, leaf

_LOT_COLUMNS = [
    "lot_code",
    "lot_status_at_open",
    "current_lot_status",
    "on_hand_units_at_open",
    "shipped_units_at_open",
    "containment",
]
_EXPOSURE_COLUMNS = [
    "customer_code",
    "order_reference",
    "lot_code",
    "shipped_units",
    "returned_units",
    "destroyed_units",
    "written_off_units",
    "outstanding_units",
    "notified_at",
]


def _document(args: argparse.Namespace, payload: dict[str, Any]) -> int:
    return emit_document(
        args,
        payload,
        exclude=("lots", "exposures"),
        sections=(
            ("Affected lots", "lots", _LOT_COLUMNS),
            ("Customer exposures", "exposures", _EXPOSURE_COLUMNS),
        ),
    )


def _open(args: argparse.Namespace) -> int:
    payload = recall.open_recall(
        args.conn,
        customer_code=args.customer,
        sku=args.sku,
        reason=args.reason,
        severity=args.severity,
        lot_codes=args.lot or None,
        expiry_from=args.expiry_from or "",
        expiry_to=args.expiry_to or "",
        received_from=args.received_from or "",
        received_to=args.received_to or "",
        note=args.note or "",
        actor=args.actor,
    )
    return _document(args, payload)


def _show(args: argparse.Namespace) -> int:
    return _document(args, recall.get_recall(args.conn, args.number))


def _contain(args: argparse.Namespace) -> int:
    return _document(args, recall.contain_recall(args.conn, args.number, actor=args.actor))


def _notify(args: argparse.Namespace) -> int:
    payload = recall.mark_notified(
        args.conn, args.number, customer_code=args.customer, actor=args.actor
    )
    return _document(args, payload)


def _recover(args: argparse.Namespace) -> int:
    payload = recall_recovery.record_recovery(
        args.conn,
        args.number,
        customer_code=args.customer,
        order_reference=args.order,
        lot_code=args.lot,
        kind=args.kind,
        qty=args.qty,
        reference=args.reference or "",
        reason=args.reason or "",
        actor=args.actor,
    )
    return _document(args, payload)


def _close(args: argparse.Namespace) -> int:
    payload = recall_recovery.close_recall(
        args.conn,
        args.number,
        write_off_reason=args.write_off_reason or "",
        actor=args.actor,
    )
    return _document(args, payload)


def _cancel(args: argparse.Namespace) -> int:
    payload = recall_recovery.cancel_recall(
        args.conn, args.number, reason=args.reason, actor=args.actor
    )
    return _document(args, payload)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "recall", "lot recall management")
    open_cmd = leaf(leaves, "open", "open a recall over a product scope", _open)
    open_cmd.add_argument("customer")
    open_cmd.add_argument("sku")
    open_cmd.add_argument("--reason", required=True)
    open_cmd.add_argument(
        "--severity", choices=["low", "medium", "high", "critical"], default="high"
    )
    open_cmd.add_argument("--lot", action="append", help="lot code in scope, repeatable")
    open_cmd.add_argument("--expiry-from", help="expiry range start YYYY-MM-DD")
    open_cmd.add_argument("--expiry-to", help="expiry range end YYYY-MM-DD")
    open_cmd.add_argument("--received-from", help="received window start YYYY-MM-DD")
    open_cmd.add_argument("--received-to", help="received window end YYYY-MM-DD")
    open_cmd.add_argument("--note")
    listing = leaf(leaves, "list", "list recalls", _list)
    listing.add_argument("--status")
    listing.add_argument("--customer")
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(leaves, "show", "show one recall with lots and exposures", _show)
    show.add_argument("number")
    contain = leaf(leaves, "contain", "quarantine every affected lot", _contain)
    contain.add_argument("number")
    notify = leaf(leaves, "notify", "mark customer exposures as notified", _notify)
    notify.add_argument("number")
    notify.add_argument("--customer", help="only this customer (default all)")
    recover = leaf(leaves, "recover", "record recovered shipped units", _recover)
    recover.add_argument("number")
    recover.add_argument("customer")
    recover.add_argument("order")
    recover.add_argument("lot")
    recover.add_argument("kind", choices=["returned", "destroyed", "written_off"])
    recover.add_argument("qty", type=int)
    recover.add_argument("--reference", help="RMA number (returned) or certificate")
    recover.add_argument("--reason", help="required for destroyed/written_off")
    close = leaf(leaves, "close", "close a contained, accounted recall", _close)
    close.add_argument("number")
    close.add_argument("--write-off-reason", help="write off outstanding units with this reason")
    cancel = leaf(leaves, "cancel", "cancel an untouched open recall", _cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason", required=True)
    report = leaf(leaves, "report", "recall summary, exposure, or notifications", _report)
    report.add_argument("number", nargs="?", help="recall number (not needed with --aging)")
    report.add_argument("--exposure", action="store_true", help="customer exposure table")
    report.add_argument("--notifications", action="store_true", help="who must be told")
    report.add_argument("--unnotified", action="store_true", help="only unnotified customers")
    report.add_argument("--aging", action="store_true", help="open recalls by age")
    report.add_argument("--as-of", help="aging reference date YYYY-MM-DD")
    report.add_argument("--customer")
    report.add_argument("--status")


# Re-exported so existing imports keep working; register() above resolves
# _list/_report from this namespace at call time, after these imports run.
from frostline.recall_cli_reads import _LIST_COLUMNS as _LIST_COLUMNS  # noqa: E402, PLC0414
from frostline.recall_cli_reads import _list as _list  # noqa: E402, PLC0414
from frostline.recall_cli_reads import _report as _report  # noqa: E402, PLC0414
