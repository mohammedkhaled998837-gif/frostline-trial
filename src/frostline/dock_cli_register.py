"""Detention billing handlers and CLI registration for the dock group.

Split from :mod:`frostline.commands_dock` (which owns the remaining
leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import detention_billing, dock_reports
from frostline.command_common import (
    bill_preview_handler,
    billed_handler,
    emit_result,
    group,
    leaf,
    register_billing_leaves,
    release_handler,
    unbilled_handler,
)
from frostline.commands_dock import (
    _appointment_book,
    _appointment_cancel,
    _appointment_check_in,
    _appointment_complete,
    _appointment_list,
    _appointment_loading,
    _appointment_no_show,
    _appointment_show,
    _carrier_add,
    _carrier_list,
    _carrier_show,
    _carrier_status,
    _door_add,
    _door_list,
    _door_show,
    _door_status,
)


def _bill_assign(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        detention_billing.assign_detention_customer(
            args.conn,
            appointment_number=args.number,
            customer_code=args.customer,
            note=args.note,
            actor=args.actor,
        ),
    )


_bill_preview = bill_preview_handler(
    detention_billing.preview_detention_billing,
    exclude=("lines", "appointments"),
    sections=(
        (
            "Appointments to bill",
            "appointments",
            ["number", "departed_at", "detention_minutes", "charge_cents"],
        ),
    ),
)
_unbilled = unbilled_handler(
    detention_billing.unbilled_detention,
    exclude=("appointments", "unassigned", "buckets", "bucket_cents"),
    sections=(
        (
            "Unbilled detention",
            "appointments",
            [
                "number",
                "carrier_code",
                "customer_code",
                "payer_source",
                "departed_at",
                "age_days",
                "charge_display",
            ],
        ),
        (
            "Unassigned detention (no payer yet)",
            "unassigned",
            ["number", "carrier_code", "departed_at", "age_days", "charge_display"],
        ),
    ),
)
_billed = billed_handler(
    detention_billing.billed_detention,
    [
        "appointment_number",
        "carrier_code",
        "customer_code",
        "invoice_number",
        "invoice_status",
        "detention_minutes",
        "charge_display",
        "billed_at",
        "active",
    ],
)
_release = release_handler(detention_billing.release_detention_appointments)


def _register_doors(leaves: Any) -> None:
    sub = group(leaves, "door", "dock door registry")
    add = leaf(sub, "add", "register a dock door", _door_add)
    add.add_argument("code")
    add.add_argument("--name", default="")
    add.add_argument("--site", help="site code the door belongs to")
    add.add_argument("--kind", choices=dock_reports.DOOR_KINDS, default="both")
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list dock doors", _door_list)
    listing.add_argument("--status", choices=dock_reports.DOOR_STATUSES)
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(sub, "show", "show a dock door", _door_show)
    show.add_argument("code")
    status = leaf(sub, "status", "set door active/maintenance/retired", _door_status)
    status.add_argument("code")
    status.add_argument("status", choices=dock_reports.DOOR_STATUSES)


def _register_carriers(leaves: Any) -> None:
    sub = group(leaves, "carrier", "carrier registry")
    add = leaf(sub, "add", "register a carrier", _carrier_add)
    add.add_argument("code")
    add.add_argument("name")
    add.add_argument("--contact-name")
    add.add_argument("--contact-email")
    add.add_argument("--contact-phone")
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list carriers", _carrier_list)
    listing.add_argument("--status", choices=dock_reports.CARRIER_STATUSES)
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(sub, "show", "show a carrier", _carrier_show)
    show.add_argument("code")
    status = leaf(sub, "status", "set carrier active/suspended/closed", _carrier_status)
    status.add_argument("code")
    status.add_argument("status", choices=dock_reports.CARRIER_STATUSES)


def _register_appointments(leaves: Any) -> None:
    sub = group(leaves, "appointment", "dock appointment bookings")
    book = leaf(sub, "book", "book a door window for a carrier", _appointment_book)
    book.add_argument("door")
    book.add_argument("carrier")
    book.add_argument("kind", choices=dock_reports.APPOINTMENT_KINDS)
    book.add_argument("window_start", help="window start, e.g. 2026-12-27T08:00:00Z")
    book.add_argument("window_end", help="window end, e.g. 2026-12-27T10:00:00Z")
    book.add_argument("--reference-kind", choices=dock_reports.REFERENCE_KINDS)
    book.add_argument("--reference-code")
    book.add_argument(
        "--detention-rate",
        help="detention charge per minute past window end, e.g. 0.85",
    )
    book.add_argument("--note", default="")
    listing = leaf(sub, "list", "list appointments in window order", _appointment_list)
    listing.add_argument("--status", choices=dock_reports.APPOINTMENT_STATUSES)
    listing.add_argument("--door")
    listing.add_argument("--carrier")
    listing.add_argument("--date", help="only windows starting on this UTC date")
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(sub, "show", "show an appointment", _appointment_show)
    show.add_argument("number")
    check_in = leaf(sub, "check-in", "record actual arrival", _appointment_check_in)
    check_in.add_argument("number")
    check_in.add_argument("--at", help="arrival timestamp (default now)")
    loading = leaf(sub, "loading", "mark loading/unloading started", _appointment_loading)
    loading.add_argument("number")
    loading.add_argument("--at", help="loading start timestamp (default now)")
    complete = leaf(sub, "complete", "record departure and settle detention", _appointment_complete)
    complete.add_argument("number")
    complete.add_argument("--at", help="departure timestamp (default now)")
    cancel = leaf(sub, "cancel", "cancel a booking that has not checked in", _appointment_cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason", default="")
    no_show = leaf(
        sub, "no-show", "declare a no-show after window end plus grace", _appointment_no_show
    )
    no_show.add_argument("number")
    no_show.add_argument("--at", help="evaluate as of this timestamp (default now)")


def _register_billing(leaves: Any) -> None:
    assign = leaf(
        leaves,
        "bill-assign",
        "name the customer who pays an appointment's detention",
        _bill_assign,
    )
    assign.add_argument("number")
    assign.add_argument("customer")
    assign.add_argument("--note", default="")
    register_billing_leaves(
        leaves,
        preview=_bill_preview,
        unbilled=_unbilled,
        billed=_billed,
        release=_release,
        preview_help="detention the next invoice would charge",
        unbilled_help="settled detention not yet invoiced",
        billed_help="detention claimed by invoices",
        release_help="release a void invoice's detention for rebilling",
    )
