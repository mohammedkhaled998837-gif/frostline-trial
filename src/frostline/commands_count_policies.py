"""CLI group: count-policies (ABC cycle-count programme).

Examples:
    frostline count-policies create STD --name "Standard programme" \\
        --a-min-units 500 --b-min-units 100 \\
        --a-days 30 --b-days 90 --c-days 180 --tolerance-bps 200
    frostline count-policies activate STD
    frostline count-policies due
    frostline count-policies generate --horizon-days 7
    frostline count-policies tasks
    frostline count-policies report variance --from 2026-01-01 --to 2026-01-31
    frostline count-policies report compliance

Velocity is gross movement units in the trailing window; A locations
are counted most often. Only one policy is active at a time, and
only the active policy generates schedule items and labour tasks.
"""

from __future__ import annotations

import argparse

from frostline import count_policies, count_policies_reports
from frostline.command_common import (
    emit_document,
    emit_result,
    list_handler,
    report_handler,
)

POLICY_COLUMNS = [
    "code",
    "name",
    "status",
    "window_days",
    "a_min_velocity_units",
    "b_min_velocity_units",
    "a_frequency_days",
    "b_frequency_days",
    "c_frequency_days",
    "tolerance_bps",
]
PRODUCT_COLUMNS = [
    "customer_code",
    "sku",
    "velocity_units",
    "on_hand_units",
    "abc_class",
]
LOCATION_COLUMNS = [
    "location_code",
    "chamber_code",
    "velocity_units",
    "abc_class",
    "frequency_days",
    "last_counted_at",
    "due_date",
    "days_overdue",
]
BUCKET_COLUMNS = [
    "abc_class",
    "counts_completed",
    "lines_counted",
    "exact_lines",
    "accuracy_bp",
    "within_tolerance_bp",
    "shrinkage_units",
    "overage_units",
    "net_variance_units",
]


def _terms_kwargs(args: argparse.Namespace) -> dict[str, object]:
    """Policy terms shared by the create and amend leaves."""
    return {
        "name": args.name,
        "window_days": args.window_days,
        "a_min_velocity_units": args.a_min_units,
        "b_min_velocity_units": args.b_min_units,
        "a_frequency_days": args.a_days,
        "b_frequency_days": args.b_days,
        "c_frequency_days": args.c_days,
        "tolerance_bps": args.tolerance_bps,
        "count_minutes": args.count_minutes,
        "actor": args.actor,
    }


def _create(args: argparse.Namespace) -> int:
    payload = count_policies.create_policy(
        args.conn,
        code=args.code,
        note=args.note or "",
        **_terms_kwargs(args),  # type: ignore[arg-type]
    )
    return emit_result(args, payload)


_list = list_handler(
    count_policies.list_policies,
    POLICY_COLUMNS,
    (("status", "status"), ("limit", "limit")),
)


def _show(args: argparse.Namespace) -> int:
    return emit_result(args, count_policies.get_policy(args.conn, args.code))


def _amend(args: argparse.Namespace) -> int:
    payload = count_policies.amend_policy(
        args.conn,
        args.code,
        note=args.note,
        **_terms_kwargs(args),  # type: ignore[arg-type]
    )
    return emit_result(args, payload)


def _activate(args: argparse.Namespace) -> int:
    payload = count_policies.activate_policy(args.conn, args.code, actor=args.actor)
    return emit_result(args, payload)


def _retire(args: argparse.Namespace) -> int:
    payload = count_policies.retire_policy(args.conn, args.code, actor=args.actor)
    return emit_result(args, payload)


_classify_products = report_handler(
    count_policies.classify_products,
    PRODUCT_COLUMNS,
    rows_key="products",
    filters=(("policy_code", "policy"), ("as_of", "as_of"), ("limit", "limit")),
)

_classify_locations = report_handler(
    count_policies.classify_locations,
    LOCATION_COLUMNS,
    rows_key="locations",
    filters=(("policy_code", "policy"), ("as_of", "as_of")),
)

_due = list_handler(
    count_policies.due_locations,
    LOCATION_COLUMNS,
    (("policy_code", "policy"), ("as_of", "as_of"), ("horizon_days", "horizon_days")),
)


def _report_variance(args: argparse.Namespace) -> int:
    report = count_policies_reports.variance_analytics(
        args.conn,
        period_start=args.from_date,
        period_end=args.to_date,
        policy_code=args.policy,
    )
    return emit_document(
        args,
        report,
        exclude=("by_class", "by_chamber", "shrinkage_trend"),
        sections=(
            ("By class", "by_class", BUCKET_COLUMNS),
            (
                "By chamber",
                "by_chamber",
                ["chamber_code", *BUCKET_COLUMNS[1:]],
            ),
            ("Shrinkage trend", "shrinkage_trend", ["month", *BUCKET_COLUMNS[1:]]),
        ),
    )


def _report_compliance(args: argparse.Namespace) -> int:
    report = count_policies_reports.compliance_report(
        args.conn, policy_code=args.policy, as_of=args.as_of, limit=args.limit
    )
    return emit_document(
        args,
        report,
        exclude=("by_class", "due_locations"),
        sections=(
            ("By class", "by_class", ["abc_class", "locations", "due", "overdue"]),
            ("Due locations", "due_locations", LOCATION_COLUMNS),
        ),
    )


# Re-exported before the registration import below, which reads these
# handlers back from this module.
from frostline.count_policies_cli_schedule import (  # noqa: E402, I001
    CREATED_COLUMNS as CREATED_COLUMNS,  # noqa: PLC0414
)
from frostline.count_policies_cli_schedule import (  # noqa: E402
    SCHEDULE_COLUMNS as SCHEDULE_COLUMNS,  # noqa: PLC0414
)
from frostline.count_policies_cli_schedule import (  # noqa: E402
    TASK_COLUMNS as TASK_COLUMNS,  # noqa: PLC0414
)
from frostline.count_policies_cli_schedule import (  # noqa: E402
    _cancel_item as _cancel_item,  # noqa: PLC0414
)
from frostline.count_policies_cli_schedule import _generate as _generate  # noqa: E402, PLC0414
from frostline.count_policies_cli_schedule import _schedule as _schedule  # noqa: E402, PLC0414
from frostline.count_policies_cli_schedule import _tasks as _tasks  # noqa: E402, PLC0414
from frostline.count_policies_cli_register import (  # noqa: E402
    _add_policy_scope as _add_policy_scope,  # noqa: PLC0414
)
from frostline.count_policies_cli_register import _add_terms as _add_terms  # noqa: E402, PLC0414
from frostline.count_policies_cli_register import _register_count_policies  # noqa: E402


def register(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    _register_count_policies(subparsers)
