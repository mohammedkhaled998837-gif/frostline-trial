"""CLI group: transport (delivery routes, stops, POD, reports).

Examples:
    frostline transport route create --date 2026-12-27 --plate TRL-441 \\
        --driver "Sam Reyes" --temp-min -25 --temp-max -18
    frostline transport stop add RTE-2026-0001 ORD-1 --planned-at 2026-12-27T09:00:00Z
    frostline transport depart RTE-2026-0001
    frostline transport arrive RTE-2026-0001 1
    frostline transport pod RTE-2026-0001 1 --received 40 --signature "Jo Lee"
    frostline transport temp-check RTE-2026-0001 --temp -21.5
    frostline transport complete RTE-2026-0001 --fuel-cents 8500 --driver-cents 22000
    frostline transport report cost --since 2026-12-01 --until 2026-12-31

Proof of delivery records what the customer signed for; it does not
change order fulfilment.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import transport
from frostline.command_common import (
    document_handler,
    emit_document,
    group,
    list_handler,
)
from frostline.validation import parse_temp_milli

ROUTE_COLUMNS = [
    "number",
    "route_date",
    "vehicle_plate",
    "driver_name",
    "status",
    "stop_count",
    "delivered_stops",
    "failed_stops",
    "received_qty",
    "total_cost_cents",
]
STOP_COLUMNS = [
    "sequence",
    "order_reference",
    "customer_code",
    "status",
    "planned_at",
    "arrived_at",
    "expected_qty",
    "received_qty",
    "signature_name",
    "exception_kind",
]


def _emit_route(args: argparse.Namespace, route: dict[str, Any]) -> int:
    return emit_document(args, route, exclude=("stops",), sections=((None, "stops", STOP_COLUMNS),))


def _route_handler(
    service_fn: Any,
    fields: tuple[tuple[str, str], ...] = (),
    *,
    positional: tuple[str, ...] = (),
    actor: bool = True,
) -> Any:
    """A leaf that prints the route document with its stops section."""
    return document_handler(
        service_fn,
        fields,
        positional=positional,
        actor=actor,
        exclude=("stops",),
        sections=((None, "stops", STOP_COLUMNS),),
    )


def _route_create(args: argparse.Namespace) -> int:
    return _emit_route(
        args,
        transport.create_route(
            args.conn,
            route_date=args.date,
            vehicle_plate=args.plate,
            driver_name=args.driver,
            planned_depart_at=args.planned_depart,
            temp_min_milli=(
                parse_temp_milli(args.temp_min, field="minimum temperature")
                if args.temp_min is not None
                else None
            ),
            temp_max_milli=(
                parse_temp_milli(args.temp_max, field="maximum temperature")
                if args.temp_max is not None
                else None
            ),
            note=args.note,
            actor=args.actor,
        ),
    )


_route_list = list_handler(
    transport.list_routes,
    ROUTE_COLUMNS,
    (("status", "status"), ("since", "since"), ("until", "until")),
)
_route_show = _route_handler(transport.get_route, positional=("number",), actor=False)
_stop_add = _route_handler(
    transport.add_stop,
    (
        ("route_number", "number"),
        ("order_reference", "order"),
        ("sequence", "sequence"),
        ("planned_at", "planned_at"),
        ("note", "note"),
    ),
)
_stop_remove = _route_handler(
    transport.remove_stop, (("route_number", "number"), ("sequence", "sequence"))
)
_depart = _route_handler(transport.depart_route, (("route_number", "number"), ("at", "at")))
_arrive = _route_handler(
    transport.arrive_stop,
    (("route_number", "number"), ("sequence", "sequence"), ("at", "at")),
)


_pod = _route_handler(
    transport.record_pod,
    (
        ("route_number", "number"),
        ("sequence", "sequence"),
        ("received_qty", "received"),
        ("signature_name", "signature"),
        ("exception_kind", "exception"),
        ("exception_note", "note"),
        ("at", "at"),
    ),
)
_fail = _route_handler(
    transport.fail_stop,
    (
        ("route_number", "number"),
        ("sequence", "sequence"),
        ("exception_kind", "exception"),
        ("exception_note", "note"),
        ("at", "at"),
    ),
)
_COST_FIELDS = (
    ("fuel_cents", "fuel_cents"),
    ("tolls_cents", "tolls_cents"),
    ("driver_cents", "driver_cents"),
)
_costs = _route_handler(transport.set_costs, (("route_number", "number"), *_COST_FIELDS))
_complete = _route_handler(
    transport.complete_route,
    (("route_number", "number"), ("at", "at"), *_COST_FIELDS),
)
_cancel = _route_handler(transport.cancel_route, (("route_number", "number"), ("reason", "reason")))


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "transport", "delivery routes, stops, and proof of delivery")
    _register_route(leaves)
    _register_stops(leaves)
    _register_run(leaves)
    _register_reports(leaves)


# The report and temperature-check leaves live in
# ``transport_cli_reports`` (split for size); re-exported here so
# callers see one transport CLI module. This import must precede the
# registration import below, which reads these names back.
from frostline.transport_cli_reports import COST_COLUMNS as COST_COLUMNS  # noqa: E402, I001, PLC0414
from frostline.transport_cli_reports import EXCEPTION_COLUMNS as EXCEPTION_COLUMNS  # noqa: E402, PLC0414
from frostline.transport_cli_reports import TEMP_COLUMNS as TEMP_COLUMNS  # noqa: E402, PLC0414
from frostline.transport_cli_reports import _report_cost as _report_cost  # noqa: E402, PLC0414
from frostline.transport_cli_reports import _report_exceptions as _report_exceptions  # noqa: E402, PLC0414
from frostline.transport_cli_reports import _report_on_time as _report_on_time  # noqa: E402, PLC0414
from frostline.transport_cli_reports import _report_temp as _report_temp  # noqa: E402, PLC0414
from frostline.transport_cli_reports import _temp_check as _temp_check  # noqa: E402, PLC0414
from frostline.transport_cli_register import (  # noqa: E402
    _add_cost_args,  # noqa: F401
    _add_period_args,  # noqa: F401
    _register_reports,
    _register_route,
    _register_run,
    _register_stops,
)
