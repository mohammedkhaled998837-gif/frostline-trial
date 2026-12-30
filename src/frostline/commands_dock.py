"""CLI group: dock (doors, carriers, appointments, reports).

Examples:
    frostline dock door add DOCK-1 --kind inbound --site MAIN
    frostline dock carrier add FASTHAUL "Fast Haul Ltd" \\
        --contact-email ops@fasthaul.example
    frostline dock appointment book DOCK-1 FASTHAUL receive \\
        2026-12-27T08:00:00Z 2026-12-27T10:00:00Z \\
        --reference-kind receipt --reference-code RCV-1001 \\
        --detention-rate 0.85
    frostline dock appointment check-in APT-2026-0001
    frostline dock appointment loading APT-2026-0001
    frostline dock appointment complete APT-2026-0001
    frostline dock report utilization --since 2026-12-01 --until 2026-12-31
    frostline dock report punctuality --since 2026-12-01 --until 2026-12-31
    frostline dock report detention --since 2026-12-01 --until 2026-12-31
    frostline dock bill-assign APT-2026-0001 ACME
    frostline dock bill-preview ACME --from 2026-12-01 --to 2026-12-31
    frostline dock unbilled
    frostline dock billed --invoice INV-2026-0001
    frostline dock release INV-2026-0001 --reason "invoice voided"

The detention rate is money per minute past the booked window end,
parsed to exact cents; the booked rate is stored on the appointment.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import dock, dock_reports
from frostline.command_common import (
    add_handler,
    emit_result,
    emit_rows,
    group,
    leaf,
)
from frostline.money import parse_cents

DOOR_COLUMNS = ["code", "name", "site_code", "kind", "status"]
CARRIER_COLUMNS = ["code", "name", "contact_name", "contact_email", "status"]
APPOINTMENT_COLUMNS = [
    "number",
    "door_code",
    "carrier_code",
    "kind",
    "status",
    "window_start",
    "window_end",
    "reference_code",
]


_door_add = add_handler(
    dock.create_door,
    [("code", "code"), ("name", "name"), ("site_code", "site"), ("kind", "kind"), ("note", "note")],
    empty_defaults=("name",),
)


def _door_list(args: argparse.Namespace) -> int:
    rows = dock_reports.list_doors(args.conn, status=args.status, limit=args.limit)
    return emit_rows(args, rows, DOOR_COLUMNS)


def _door_show(args: argparse.Namespace) -> int:
    return emit_result(args, dock.get_door(args.conn, args.code))


def _door_status(args: argparse.Namespace) -> int:
    return emit_result(
        args, dock.set_door_status(args.conn, args.code, status=args.status, actor=args.actor)
    )


def _carrier_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        dock.create_carrier(
            args.conn,
            code=args.code,
            name=args.name,
            contact_name=args.contact_name,
            contact_email=args.contact_email,
            contact_phone=args.contact_phone,
            note=args.note,
            actor=args.actor,
        ),
    )


def _carrier_list(args: argparse.Namespace) -> int:
    rows = dock_reports.list_carriers(args.conn, status=args.status, limit=args.limit)
    return emit_rows(args, rows, CARRIER_COLUMNS)


def _carrier_show(args: argparse.Namespace) -> int:
    return emit_result(args, dock.get_carrier(args.conn, args.code))


def _carrier_status(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        dock.set_carrier_status(args.conn, args.code, status=args.status, actor=args.actor),
    )


def _appointment_book(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        dock.book_appointment(
            args.conn,
            door_code=args.door,
            carrier_code=args.carrier,
            kind=args.kind,
            window_start=args.window_start,
            window_end=args.window_end,
            reference_kind=args.reference_kind or "",
            reference_code=args.reference_code or "",
            detention_rate_cents_per_minute=(
                parse_cents(args.detention_rate, field="detention rate")
                if args.detention_rate
                else 0
            ),
            note=args.note,
            actor=args.actor,
        ),
    )


def _appointment_list(args: argparse.Namespace) -> int:
    rows = dock_reports.list_appointments(
        args.conn,
        status=args.status,
        door_code=args.door,
        carrier_code=args.carrier,
        on_date=args.date,
        limit=args.limit,
    )
    return emit_rows(args, rows, APPOINTMENT_COLUMNS)


def _appointment_show(args: argparse.Namespace) -> int:
    return emit_result(args, dock.get_appointment(args.conn, args.number))


def _appointment_check_in(args: argparse.Namespace) -> int:
    return emit_result(
        args, dock.check_in(args.conn, args.number, arrived_at=args.at, actor=args.actor)
    )


def _appointment_loading(args: argparse.Namespace) -> int:
    return emit_result(
        args, dock.start_loading(args.conn, args.number, started_at=args.at, actor=args.actor)
    )


def _appointment_complete(args: argparse.Namespace) -> int:
    return emit_result(
        args, dock.complete(args.conn, args.number, departed_at=args.at, actor=args.actor)
    )


def _appointment_cancel(args: argparse.Namespace) -> int:
    return emit_result(
        args, dock.cancel(args.conn, args.number, reason=args.reason, actor=args.actor)
    )


def _appointment_no_show(args: argparse.Namespace) -> int:
    return emit_result(
        args, dock.mark_no_show(args.conn, args.number, as_of=args.at, actor=args.actor)
    )


from frostline.dock_cli_register import (  # noqa: E402
    _bill_assign,  # noqa: F401
    _bill_preview,  # noqa: F401
    _billed,  # noqa: F401
    _register_appointments,
    _register_billing,
    _register_carriers,
    _register_doors,
    _release,  # noqa: F401
    _unbilled,  # noqa: F401
)
from frostline.dock_cli_reports import (  # noqa: E402
    _add_period,
    _report_detention,
    _report_punctuality,
    _report_utilization,
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "dock", "carrier dock doors, appointments, detention")
    _register_doors(leaves)
    _register_carriers(leaves)
    _register_appointments(leaves)
    report = group(leaves, "report", "dock utilization, punctuality, detention")
    utilization = leaf(
        report, "utilization", "booked vs occupied minutes per door", _report_utilization
    )
    _add_period(utilization)
    punctuality = leaf(report, "punctuality", "carrier arrival punctuality", _report_punctuality)
    _add_period(punctuality)
    detention = leaf(
        report, "detention", "detention minutes and charges per carrier", _report_detention
    )
    _add_period(detention)
    _register_billing(leaves)
