"""Handler factories for CLI command groups.

Every ``commands_*`` module registers leaf commands the same way and
prints results the same way: JSON for scripts, aligned tables and
records for operators. The registration/output mechanics live in
``command_scaffold`` and the charge-once billing leaves in
``billing_leaves`` (both re-exported below); the handler factories
live here once so a command module only carries its own arguments
and service calls, and so every group behaves identically for
``--json``/``--actor`` and exit codes.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from typing import Any

# Filter mappings shared by paged list leaves: each pair names the
# service keyword and the argparse attribute supplying it (see
# ``list_handler``). A leaf with its own filters ahead of the shared
# tail splices them in, e.g. ``(("name", "name"), *STATUS_PAGE_FILTERS)``,
# keeping the keyword order its service call has always used.
PAGE_FILTERS: tuple[tuple[str, str], ...] = (("limit", "limit"), ("offset", "offset"))
STATUS_PAGE_FILTERS: tuple[tuple[str, str], ...] = (("status", "status"), *PAGE_FILTERS)
# Door-window groups (blackouts, door maintenance) share the list
# filters and booked-appointments section their leaves report.
DOOR_WINDOW_FILTERS: tuple[tuple[str, str], ...] = (
    ("door_code", "door"),
    ("status", "status"),
    ("since", "since"),
    ("until", "until"),
    *PAGE_FILTERS,
)
APPOINTMENT_CONFLICT_SECTIONS: tuple[tuple[str | None, str, list[str]], ...] = (
    (
        "Booked appointments left alone",
        "appointment_conflicts",
        ["number", "status", "window_start", "window_end"],
    ),
)


def list_handler(
    list_fn: Any,
    columns: list[str],
    filters: Sequence[tuple[str, str]] = (),
    *,
    positional: Sequence[str] = (),
) -> Any:
    """Handler for a list leaf: service rows printed as a table.

    ``filters`` pairs each service keyword with the argparse
    attribute that supplies it, and ``positional`` names attributes
    passed positionally after the connection, so a command module
    declares its argument mapping once instead of repeating the
    call-and-emit scaffolding per leaf.
    """

    def handler(args: argparse.Namespace) -> int:
        kwargs = {keyword: getattr(args, attribute) for keyword, attribute in filters}
        args_tuple = tuple(getattr(args, attribute) for attribute in positional)
        return emit_rows(args, list_fn(args.conn, *args_tuple, **kwargs), columns)

    return handler


def register_enabled_list_leaf(
    leaves: Any, help_text: str, list_fn: Any, columns: list[str]
) -> None:
    """Register ``list [--enabled|--disabled] [--limit] [--offset]``.

    ``list_fn`` takes ``enabled`` (``None`` for both states),
    ``limit``, and ``offset`` keywords; rows print under ``columns``.
    """
    list_leaf = leaf(
        leaves,
        "list",
        help_text,
        list_handler(
            list_fn,
            columns,
            filters=(("enabled", "enabled"), *PAGE_FILTERS),
        ),
    )
    state = list_leaf.add_mutually_exclusive_group()
    state.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    state.add_argument("--disabled", dest="enabled", action="store_false")
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)


def register_door_window_list_leaf(
    leaves: Any, help_text: str, list_fn: Any, columns: list[str], statuses: Sequence[str]
) -> None:
    """Register ``list [--door] [--status] [--since] [--until]`` for door windows."""
    list_leaf = leaf(
        leaves, "list", help_text, list_handler(list_fn, columns, filters=DOOR_WINDOW_FILTERS)
    )
    list_leaf.add_argument("--door", help="only this door code")
    list_leaf.add_argument("--status", choices=statuses, help="only this status")
    list_leaf.add_argument("--since", help="windows ending after this UTC ISO instant")
    list_leaf.add_argument("--until", help="windows starting before this UTC ISO instant")
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)


def add_allow_booked(parser: Any, help_text: str) -> None:
    """Add ``--allow-booked``: proceed over booked appointments, reporting them."""
    parser.add_argument("--allow-booked", action="store_true", help=help_text)


def report_handler(
    report_fn: Any,
    columns: list[str],
    *,
    rows_key: str,
    filters: Sequence[tuple[str, str]] = (),
) -> Any:
    """Handler for a report leaf whose rows live under ``rows_key``."""

    def handler(args: argparse.Namespace) -> int:
        kwargs = {keyword: getattr(args, attribute) for keyword, attribute in filters}
        report = report_fn(args.conn, **kwargs)
        return emit_report_rows(args, report, report[rows_key], columns)

    return handler


def _mapped_kwargs(
    args: argparse.Namespace,
    fields: Sequence[tuple[str, str]],
    empty_defaults: Sequence[str],
) -> dict[str, Any]:
    return {
        keyword: (getattr(args, attribute) or "")
        if keyword in empty_defaults
        else getattr(args, attribute)
        for keyword, attribute in fields
    }


def result_handler(
    service_fn: Any,
    fields: Sequence[tuple[str, str]] = (),
    *,
    positional: Sequence[str] = (),
    empty_defaults: Sequence[str] = (),
    fixed: dict[str, Any] | None = None,
    actor: bool = True,
) -> Any:
    """Handler for a leaf that prints one service result.

    ``positional`` names argparse attributes passed after the
    connection and ``fields`` pairs each service keyword with the
    attribute supplying it; keywords in ``empty_defaults`` pass ``""``
    when the operator left the option unset, matching the service
    defaults, and ``fixed`` supplies constant keywords the leaf
    itself decides. The actor is forwarded unless the service
    takes none.
    """

    def handler(args: argparse.Namespace) -> int:
        kwargs = _mapped_kwargs(args, fields, empty_defaults)
        kwargs.update(fixed or {})
        if actor:
            kwargs["actor"] = args.actor
        args_tuple = tuple(getattr(args, attribute) for attribute in positional)
        return emit_result(args, service_fn(args.conn, *args_tuple, **kwargs))

    return handler


def document_handler(
    service_fn: Any,
    fields: Sequence[tuple[str, str]] = (),
    *,
    positional: Sequence[str] = (),
    empty_defaults: Sequence[str] = (),
    actor: bool = False,
    exclude: Sequence[str] = (),
    sections: Sequence[tuple[str | None, str, list[str]]] = (),
) -> Any:
    """Handler for a leaf that prints a service document with sections."""

    def handler(args: argparse.Namespace) -> int:
        kwargs = _mapped_kwargs(args, fields, empty_defaults)
        if actor:
            kwargs["actor"] = args.actor
        args_tuple = tuple(getattr(args, attribute) for attribute in positional)
        result = service_fn(args.conn, *args_tuple, **kwargs)
        return emit_document(args, result, exclude=exclude, sections=sections)

    return handler


def add_handler(
    create_fn: Any,
    fields: Sequence[tuple[str, str]],
    *,
    empty_defaults: Sequence[str] = (),
) -> Any:
    """Handler for a create leaf: mapped arguments plus the actor."""
    return result_handler(create_fn, fields, empty_defaults=empty_defaults)


# Charge-once billing leaves live in ``billing_leaves`` (split for
# size); re-exported here so callers see one module.
from frostline.billing_leaves import bill_preview_handler as bill_preview_handler  # noqa: E402, PLC0414
from frostline.billing_leaves import billed_handler as billed_handler  # noqa: E402, PLC0414
from frostline.billing_leaves import register_billing_leaves as register_billing_leaves  # noqa: E402, PLC0414
from frostline.billing_leaves import release_handler as release_handler  # noqa: E402, PLC0414
from frostline.billing_leaves import unbilled_handler as unbilled_handler  # noqa: E402, PLC0414

# Registration/output scaffolding lives in ``command_scaffold``
# (split for size); re-exported here so callers see one module.
from frostline.command_scaffold import AGING_COLUMNS as AGING_COLUMNS  # noqa: E402, PLC0414
from frostline.command_scaffold import FORECAST_BACKTEST_FIELDS as FORECAST_BACKTEST_FIELDS  # noqa: E402, PLC0414
from frostline.command_scaffold import FORECAST_DEMAND_FIELDS as FORECAST_DEMAND_FIELDS  # noqa: E402, PLC0414
from frostline.command_scaffold import (  # noqa: E402
    FORECAST_REPLENISHMENT_FIELDS as FORECAST_REPLENISHMENT_FIELDS,  # noqa: PLC0414
)
from frostline.command_scaffold import FORECAST_STOCKOUT_FIELDS as FORECAST_STOCKOUT_FIELDS  # noqa: E402, PLC0414
from frostline.command_scaffold import emit_document as emit_document  # noqa: E402, PLC0414
from frostline.command_scaffold import emit_files_document as emit_files_document  # noqa: E402, PLC0414
from frostline.command_scaffold import emit_report_rows as emit_report_rows  # noqa: E402, PLC0414
from frostline.command_scaffold import emit_result as emit_result  # noqa: E402, PLC0414
from frostline.command_scaffold import emit_rows as emit_rows  # noqa: E402, PLC0414
from frostline.command_scaffold import forecast_rows as forecast_rows  # noqa: E402, PLC0414
from frostline.command_scaffold import group as group  # noqa: E402, PLC0414
from frostline.command_scaffold import leaf as leaf  # noqa: E402, PLC0414
