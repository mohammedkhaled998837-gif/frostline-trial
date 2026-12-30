"""CLI groups: count, damage, expiry.

Examples:
    frostline count start A-01-1 --by sam
    frostline count blind 4
    frostline count record 4 --lot ACME:PEAS:LOT-9 --qty 38
    frostline count complete 4
    frostline damage report --lot LOT-9 --location A-01-1 --qty 3 \\
        --reason "crushed cases" --disposition quarantine
    frostline expiry sweep
    frostline expiry near --days 14
    frostline expiry release ACME:PEAS:LOT-9 --reason "QA cleared" --to A-01-2
    frostline expiry dispose-expired --yes
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import counts, counts_damage
from frostline.command_common import emit_result
from frostline.render import emit, print_record, print_table


def _emit_count(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        emit(payload, as_json=True)
        return
    header = {key: value for key, value in payload.items() if key not in ("lines", "summary")}
    print_record(header)
    lines: list[dict[str, Any]] = payload.get("lines", [])
    if payload.get("blind"):
        print_table(
            ["lot", "product", "expiry", "counted"],
            [
                [line["lot"], line["product_name"], line["expiry_date"], line["counted_qty"]]
                for line in lines
            ],
        )
    else:
        print_table(
            ["lot", "product", "expected", "counted", "variance"],
            [
                [
                    line["lot"],
                    line["product_name"],
                    line["expected_qty"],
                    line["counted_qty"],
                    line["variance"],
                ]
                for line in lines
            ],
        )
    summary = payload.get("summary")
    if summary:
        print_record({f"summary.{key}": value for key, value in summary.items()})


def _count_start(args: argparse.Namespace) -> int:
    payload = counts.start_count(
        args.conn,
        location_code=args.location,
        counted_by=args.by,
        note=args.note,
        actor=args.actor,
    )
    _emit_count(payload, as_json=args.json)
    return 0


def _count_record(args: argparse.Namespace) -> int:
    payload = counts.record_count_line(
        args.conn,
        args.count_id,
        lot_reference=args.lot,
        counted_qty=args.qty,
        actor=args.actor,
    )
    _emit_count(payload, as_json=args.json)
    return 0


def _count_show(args: argparse.Namespace) -> int:
    _emit_count(counts.get_count(args.conn, args.count_id, blind=args.blind), as_json=args.json)
    return 0


def _count_blind(args: argparse.Namespace) -> int:
    _emit_count(counts.get_count(args.conn, args.count_id, blind=True), as_json=args.json)
    return 0


def _count_complete(args: argparse.Namespace) -> int:
    payload = counts.complete_count(
        args.conn,
        args.count_id,
        allow_uncounted=args.allow_uncounted,
        note=args.note,
        actor=args.actor,
    )
    _emit_count(payload, as_json=args.json)
    return 0


def _count_cancel(args: argparse.Namespace) -> int:
    payload = counts.cancel_count(args.conn, args.count_id, note=args.note, actor=args.actor)
    _emit_count(payload, as_json=args.json)
    return 0


def _count_list(args: argparse.Namespace) -> int:
    payload = counts.list_counts(
        args.conn, status=args.status, location_code=args.location, limit=args.limit
    )
    return emit_result(args, payload)


def _count_due(args: argparse.Namespace) -> int:
    return emit_result(args, counts.counts_due(args.conn, days=args.days, as_of=args.as_of))


def _count_accuracy(args: argparse.Namespace) -> int:
    payload = counts.accuracy_stats(args.conn, period_start=args.from_date, period_end=args.to_date)
    return emit_result(args, payload)


def _damage_report(args: argparse.Namespace) -> int:
    payload = counts_damage.report_damage(
        args.conn,
        lot_reference=args.lot,
        location_code=args.location,
        qty=args.qty,
        reason=args.reason,
        disposition=args.disposition,
        quarantine_location_code=args.quarantine_location,
        actor=args.actor,
    )
    return emit_result(args, payload)


def _damage_list(args: argparse.Namespace) -> int:
    payload = counts_damage.list_damage_events(
        args.conn,
        status=args.status,
        customer_code=args.customer,
        disposition=args.disposition,
        since=args.since,
        until=args.until,
        limit=args.limit,
    )
    return emit_result(args, payload)


def _damage_show(args: argparse.Namespace) -> int:
    return emit_result(args, counts_damage.get_damage_event(args.conn, args.event_id))


def _damage_resolve(args: argparse.Namespace) -> int:
    payload = counts_damage.resolve_damage_event(
        args.conn, args.event_id, note=args.note, actor=args.actor
    )
    return emit_result(args, payload)


def _damage_summary(args: argparse.Namespace) -> int:
    payload = counts_damage.damage_summary(args.conn, since=args.since, until=args.until)
    if args.json:
        emit(payload, as_json=True)
        return 0
    print_record(
        {key: payload[key] for key in ("since", "until", "events", "units", "open_events")}
    )
    for title, key, label in (
        ("by disposition", "by_disposition", "disposition"),
        ("by reason", "by_reason", "reason"),
        ("by customer", "by_customer", "customer_code"),
    ):
        rows = payload[key]
        if rows:
            print(title)
            print_table(
                [label, "events", "units", "open"],
                [[row[label], row["events"], row["units"], row["open_events"]] for row in rows],
            )
    return 0


def _damage_quarantine(args: argparse.Namespace) -> int:
    return emit_result(args, counts_damage.quarantined_stock(args.conn))


def register(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    _register_count(subparsers)
    _register_damage(subparsers)
    _register_expiry(subparsers)


from frostline.counts_cli_expiry import _emit_sweep as _emit_sweep  # noqa: E402, PLC0414
from frostline.counts_cli_expiry import _expiry_dispose as _expiry_dispose  # noqa: E402, PLC0414
from frostline.counts_cli_expiry import _expiry_near as _expiry_near  # noqa: E402, PLC0414
from frostline.counts_cli_expiry import _expiry_release as _expiry_release  # noqa: E402, PLC0414
from frostline.counts_cli_expiry import _expiry_stock as _expiry_stock  # noqa: E402, PLC0414
from frostline.counts_cli_expiry import _expiry_sweep as _expiry_sweep  # noqa: E402, PLC0414
from frostline.counts_cli_register import (  # noqa: E402
    _register_count,
    _register_damage,
    _register_expiry,
)
