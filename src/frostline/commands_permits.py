"""CLI group: permits (permits to work).

Examples:
    frostline permits create --type hot_work --chamber FZ-01 \\
        --work "Weld evaporator bracket" --issuer jo --acceptor sam \\
        --from 2026-12-27T08:00:00Z --until 2026-12-27T16:00:00Z
    frostline permits hazard add PTW-2026-0001 "Sparks near packaging" --risk high
    frostline permits control add PTW-2026-0001 "Fire watch posted"
    frostline permits control confirm PTW-2026-0001 1 --by jo
    frostline permits isolation add PTW-2026-0001 "Evaporator fan breaker" --lock L-44
    frostline permits issue PTW-2026-0001
    frostline permits isolation apply PTW-2026-0001 1 --by sam
    frostline permits accept PTW-2026-0001
    frostline permits close PTW-2026-0001 --handback "Area clear, fan running" \\
        --restore-isolations
    frostline permits report board
    frostline permits report alerts --within-hours 2

Issue holds the chamber against overlapping live permits, accept
needs every isolation applied, and close is the handback.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import permits, permits_reports
from frostline.command_common import (
    emit_report_rows,
    group,
    leaf,
    list_handler,
)
from frostline.permits import PERMIT_STATUSES, PERMIT_TYPES

PERMIT_COLUMNS = [
    "number",
    "permit_type",
    "site_code",
    "chamber_code",
    "status",
    "issuer",
    "acceptor",
    "valid_from",
    "valid_until",
]
BOARD_COLUMNS = [*PERMIT_COLUMNS, "window_state", "minutes_remaining"]
HISTORY_COLUMNS = [*PERMIT_COLUMNS, "closed_at", "closed_by"]


def _create(args: argparse.Namespace) -> int:
    return _emit_permit(
        args,
        permits.create_permit(
            args.conn,
            permit_type=args.permit_type,
            work_description=args.work,
            issuer=args.issuer,
            acceptor=args.acceptor,
            valid_from=args.valid_from,
            valid_until=args.valid_until,
            site_code=args.site,
            chamber_code=args.chamber,
            location_detail=args.location,
            actor=args.actor,
        ),
    )


def _show(args: argparse.Namespace) -> int:
    return _emit_permit(args, permits.get_permit(args.conn, args.number))


def _report_board(args: argparse.Namespace) -> int:
    report = permits_reports.active_board(
        args.conn, site_code=args.site, chamber_code=args.chamber, as_of=args.as_of
    )
    return emit_report_rows(args, report, report["permits"], BOARD_COLUMNS)


def _report_alerts(args: argparse.Namespace) -> int:
    report = permits_reports.expiry_alerts(
        args.conn,
        within_hours=args.within_hours,
        site_code=args.site,
        chamber_code=args.chamber,
        as_of=args.as_of,
    )
    return emit_report_rows(args, report, report["alerts"], BOARD_COLUMNS)


def _report_history(args: argparse.Namespace) -> int:
    report = permits_reports.permit_history(
        args.conn,
        period_start=args.period_from,
        period_end=args.period_to,
        site_code=args.site,
        chamber_code=args.chamber,
        limit=args.limit,
    )
    return emit_report_rows(args, report, report["permits"], HISTORY_COLUMNS)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "permits", "permits to work")
    create = leaf(leaves, "create", "draft a permit to work", _create)
    create.add_argument("--type", dest="permit_type", choices=PERMIT_TYPES, required=True)
    create.add_argument("--work", required=True, help="work description")
    create.add_argument("--issuer", required=True, help="person issuing the permit")
    create.add_argument("--acceptor", required=True, help="person accepting the work")
    create.add_argument("--from", dest="valid_from", required=True, help="valid from, UTC ISO")
    create.add_argument("--until", dest="valid_until", required=True, help="valid until, UTC ISO")
    create.add_argument("--site", help="site code")
    create.add_argument("--chamber", help="chamber code")
    create.add_argument("--location", default="", help="location detail within the site/chamber")
    listing = leaf(
        leaves,
        "list",
        "list permits",
        list_handler(
            permits.list_permits,
            PERMIT_COLUMNS,
            filters=(
                ("status", "status"),
                ("permit_type", "permit_type"),
                ("site_code", "site"),
                ("chamber_code", "chamber"),
                ("search", "search"),
                ("limit", "limit"),
            ),
        ),
    )
    listing.add_argument("--status", choices=PERMIT_STATUSES)
    listing.add_argument("--type", dest="permit_type", choices=PERMIT_TYPES)
    listing.add_argument("--site", help="only this site code")
    listing.add_argument("--chamber", help="only this chamber code")
    listing.add_argument("--search", help="match number, work, issuer, or acceptor")
    listing.add_argument("--limit", type=int, default=100)
    show = leaf(leaves, "show", "show one permit with checklist and timeline", _show)
    show.add_argument("number")
    _register_children(leaves)
    _register_lifecycle(leaves)
    report = group(leaves, "report", "live board, expiry alerts, history")
    board = leaf(report, "board", "live permits judged against the clock", _report_board)
    _add_scope_arguments(board)
    alerts = leaf(report, "alerts", "expired and soon-expiring live permits", _report_alerts)
    alerts.add_argument("--within-hours", type=int, default=4, help="expiry warning horizon")
    _add_scope_arguments(alerts)
    history = leaf(report, "history", "permits starting in a period", _report_history)
    history.add_argument(
        "--from", dest="period_from", required=True, help="period start YYYY-MM-DD"
    )
    history.add_argument("--to", dest="period_to", required=True, help="period end YYYY-MM-DD")
    history.add_argument("--site", help="only this site code")
    history.add_argument("--chamber", help="only this chamber code")
    history.add_argument("--limit", type=int, default=500)


def _add_scope_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--site", help="only this site code")
    parser.add_argument("--chamber", help="only this chamber code")
    parser.add_argument("--as-of", help="judge as of this UTC ISO time (default: now)")


# Lifecycle handlers and the permit emitter live in
# ``permits_cli_lifecycle`` (split for size); re-exported here so
# callers see one permits CLI module. Imported before
# ``permits_cli_register``, which reads these names from here.
from frostline.permits_cli_lifecycle import CONTROL_COLUMNS as CONTROL_COLUMNS  # noqa: E402, PLC0414
from frostline.permits_cli_lifecycle import EVENT_COLUMNS as EVENT_COLUMNS  # noqa: E402, PLC0414
from frostline.permits_cli_lifecycle import HAZARD_COLUMNS as HAZARD_COLUMNS  # noqa: E402, PLC0414
from frostline.permits_cli_lifecycle import (  # noqa: E402
    ISOLATION_COLUMNS as ISOLATION_COLUMNS,  # noqa: PLC0414
)
from frostline.permits_cli_lifecycle import _accept as _accept  # noqa: E402, PLC0414
from frostline.permits_cli_lifecycle import _cancel as _cancel  # noqa: E402, PLC0414
from frostline.permits_cli_lifecycle import _close as _close  # noqa: E402, PLC0414
from frostline.permits_cli_lifecycle import _emit_permit as _emit_permit  # noqa: E402, PLC0414
from frostline.permits_cli_lifecycle import _extend as _extend  # noqa: E402, PLC0414
from frostline.permits_cli_lifecycle import _issue as _issue  # noqa: E402, PLC0414
from frostline.permits_cli_lifecycle import _resume as _resume  # noqa: E402, PLC0414
from frostline.permits_cli_lifecycle import _suspend as _suspend  # noqa: E402, PLC0414
from frostline.permits_cli_register import _control_add as _control_add  # noqa: E402, PLC0414
from frostline.permits_cli_register import _control_confirm as _control_confirm  # noqa: E402, PLC0414
from frostline.permits_cli_register import _hazard_add as _hazard_add  # noqa: E402, PLC0414
from frostline.permits_cli_register import _isolation_add as _isolation_add  # noqa: E402, PLC0414
from frostline.permits_cli_register import (  # noqa: E402
    _isolation_apply as _isolation_apply,  # noqa: PLC0414
)
from frostline.permits_cli_register import (  # noqa: E402
    _isolation_restore as _isolation_restore,  # noqa: PLC0414
)
from frostline.permits_cli_register import (  # noqa: E402
    _register_children,
    _register_lifecycle,
)
