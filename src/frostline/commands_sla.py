"""CLI groups: sla (service levels, evaluation, breaches) and portal.

Examples:
    frostline sla set ACME --lead-hours 12 --otif-target 97.5 \\
        --excursion-tolerance-minutes 60
    frostline sla show ACME
    frostline sla evaluate ACME --from 2026-12-01 --to 2026-12-26
    frostline sla breaches --from 2026-12-01 --to 2026-12-26
    frostline portal export ACME ./portal-acme \\
        --from 2026-12-01 --to 2026-12-26
    frostline portal verify ./portal-acme
"""

from __future__ import annotations

import argparse
from datetime import timedelta
from typing import Any

from frostline import sla, sla_reports
from frostline.command_common import (
    emit_document,
    emit_files_document,
    emit_result,
    emit_rows,
    group,
    leaf,
)
from frostline.commands_portal import portal_group
from frostline.timeutil import format_date, today_utc


def _period(args: argparse.Namespace) -> tuple[str, str]:
    end = args.to or format_date(today_utc())
    start = args.from_date or format_date(today_utc() - timedelta(days=29))
    return start, end


def _add_period(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--from", dest="from_date", help="period start YYYY-MM-DD")
    parser.add_argument("--to", help="period end YYYY-MM-DD (default today)")


def _set(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        sla.set_service_level(
            args.conn,
            args.customer,
            dispatch_lead_hours=args.lead_hours,
            otif_target_bp=(
                sla.parse_percent_bp(args.otif_target, field="OTIF target")
                if args.otif_target is not None
                else None
            ),
            excursion_tolerance_minutes=args.excursion_tolerance_minutes,
            effective_from=args.effective_from,
            note=args.note,
            actor=args.actor,
        ),
    )


def _show(args: argparse.Namespace) -> int:
    return emit_result(args, sla.get_service_level(args.conn, args.customer))


def _list(args: argparse.Namespace) -> int:
    rows = sla.list_service_levels(args.conn, limit=args.limit)
    return emit_rows(
        args,
        rows,
        [
            "customer_code",
            "dispatch_lead_hours",
            "otif_target",
            "excursion_tolerance_minutes",
            "effective_from",
        ],
    )


def _clear(args: argparse.Namespace) -> int:
    return emit_result(args, sla.clear_service_level(args.conn, args.customer, actor=args.actor))


def _evaluate(args: argparse.Namespace) -> int:
    start, end = _period(args)
    evaluation = sla_reports.evaluate_customer(args.conn, args.customer, start=start, end=end)
    if args.json:
        return emit_result(args, evaluation)
    summary = {
        "customer_code": evaluation["customer_code"],
        "period": f"{evaluation['period_start']}..{evaluation['period_end']}",
        "configured": evaluation["service_level"]["configured"],
        "status": evaluation["status"],
        "dispatched_orders": evaluation["orders"]["dispatched_orders"],
        "otif": sla.format_percent_bp(evaluation["orders"]["otif_bp"] or 0),
        "otif_target": evaluation["service_level"]["otif_target"],
        "fill_rate": sla.format_percent_bp(evaluation["orders"]["fill_rate_bp"] or 0),
        "exposure_minutes": evaluation["excursion_exposure"]["exposure_minutes"],
        "breach_count": evaluation["breach_count"],
        "met": evaluation["met"],
    }
    return emit_document(
        args,
        {**summary, "breaches": evaluation["breaches"]},
        exclude=("breaches",),
        sections=(("Breaches", "breaches", ["kind", "severity", "detail"]),),
    )


def _breaches(args: argparse.Namespace) -> int:
    start, end = _period(args)
    report = sla_reports.breach_report(args.conn, start=start, end=end, only_breaches=not args.all)
    if args.json:
        return emit_result(args, report)
    return emit_rows(args, report["breaches"], ["customer_code", "kind", "severity", "detail"])


def _portal_export(args: argparse.Namespace) -> int:
    start, end = _period(args)
    result = sla_reports.export_portal_bundle(
        args.conn,
        args.customer,
        args.directory,
        start=start,
        end=end,
        overwrite=args.overwrite,
        actor=args.actor,
    )
    return emit_files_document(args, result)


def _portal_verify(args: argparse.Namespace) -> int:
    result = sla_reports.verify_portal_bundle(args.directory)
    emit_result(args, result)
    return 0 if result["ok"] else 1


def register(subparsers: Any) -> None:
    sla_leaves = group(subparsers, "sla", "customer service levels and breaches")
    set_cmd = leaf(
        sla_leaves,
        "set",
        "set a customer's service level (first set must state all three targets; "
        "there are no defaults)",
        _set,
    )
    set_cmd.add_argument("customer")
    set_cmd.add_argument(
        "--lead-hours",
        type=int,
        help="contracted dispatch lead hours (required on first set; later updates "
        "keep the stored value when omitted)",
    )
    set_cmd.add_argument(
        "--otif-target",
        help="OTIF target percent, e.g. 97.5 (required on first set; later updates "
        "keep the stored value when omitted)",
    )
    set_cmd.add_argument(
        "--excursion-tolerance-minutes",
        type=int,
        help="excursion exposure tolerance minutes (required on first set; later "
        "updates keep the stored value when omitted)",
    )
    set_cmd.add_argument("--effective-from", help="date the service level takes effect")
    set_cmd.add_argument("--note", help="free-text note stored with the service level")
    show = leaf(
        sla_leaves,
        "show",
        "show a customer's service level (targets are empty until one is set)",
        _show,
    )
    show.add_argument("customer")
    listing = leaf(sla_leaves, "list", "list configured service levels", _list)
    listing.add_argument("--limit", type=int, default=200)
    clear = leaf(
        sla_leaves,
        "clear",
        "remove a customer's service level, leaving no targets (not judged)",
        _clear,
    )
    clear.add_argument("customer")
    evaluate = leaf(
        sla_leaves,
        "evaluate",
        "evaluate one customer's SLA (unconfigured customers are not judged)",
        _evaluate,
    )
    evaluate.add_argument("customer")
    _add_period(evaluate)
    breaches = leaf(
        sla_leaves,
        "breaches",
        "SLA breaches across configured customers (unconfigured counted separately)",
        _breaches,
    )
    _add_period(breaches)
    breaches.add_argument(
        "--all", action="store_true", help="include full evaluations in JSON output"
    )

    portal_leaves = portal_group(subparsers)
    export = leaf(portal_leaves, "export", "export a portal bundle", _portal_export)
    export.add_argument("customer")
    export.add_argument("directory")
    _add_period(export)
    export.add_argument("--overwrite", action="store_true")
    verify = leaf(portal_leaves, "verify", "verify a portal bundle", _portal_verify)
    verify.add_argument("directory")
