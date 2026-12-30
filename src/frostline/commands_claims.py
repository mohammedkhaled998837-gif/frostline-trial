"""CLI group: claims (spoilage insurance policies and claims).

Examples:
    frostline claims policy add EXC-2026 "Northgate Insurance" excursion \\
        --deductible 500.00 --limit 250000.00 \\
        --valid-from 2026-01-01 --valid-to 2026-12-31
    frostline claims claim create EXC-2026 excursion \\
        2026-12-20T02:00:00Z 2026-12-20T09:30:00Z \\
        --description "compressor trip, chamber FZ-1 warmed"
    frostline claims line add CLM-2026-0001 --damage-event 14 \\
        --qty 120 --unit-value 18.50
    frostline claims evidence add CLM-2026-0001 excursion 7
    frostline claims claim submit CLM-2026-0001
    frostline claims claim approve CLM-2026-0001
    frostline claims claim payout CLM-2026-0001 1720.00 \\
        --date 2026-12-24 --reference WIRE-881
    frostline claims claim close CLM-2026-0001
    frostline claims report recovery

Money arguments are exact amounts parsed to cents. Approval without
an amount approves the full net claimed amount (claimed capped at
the policy limit, minus the deductible).
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import claims, claims_reports
from frostline.command_common import emit_result, emit_rows, group
from frostline.money import parse_cents

GROUP_COLUMNS = [
    "claims",
    "claimed_cents",
    "approved_cents",
    "payout_cents",
    "recovery_rate_bp",
]
UTILIZATION_COLUMNS = [
    "policy_code",
    "insurer",
    "limit_cents",
    "approved_cents",
    "payout_cents",
    "remaining_limit_cents",
    "utilization_bp",
]


def _line_add(args: argparse.Namespace) -> int:
    return _claim_result(
        args,
        claims.add_line(
            args.conn,
            args.number,
            qty_units=args.qty,
            unit_value_cents=parse_cents(args.unit_value, field="unit value"),
            damage_event_id=args.damage_event,
            lot_id=args.lot,
            note=args.note,
            actor=args.actor,
        ),
    )


def _line_remove(args: argparse.Namespace) -> int:
    return _claim_result(
        args, claims.remove_line(args.conn, args.number, args.line_id, actor=args.actor)
    )


def _evidence_add(args: argparse.Namespace) -> int:
    return _claim_result(
        args,
        claims.add_evidence(
            args.conn,
            args.number,
            kind=args.kind,
            reference=args.reference,
            note=args.note,
            actor=args.actor,
        ),
    )


def _report_status(args: argparse.Namespace) -> int:
    rows = claims_reports.claims_by_status(args.conn)
    return emit_rows(args, rows, ["status", *GROUP_COLUMNS])


def _report_cause(args: argparse.Namespace) -> int:
    rows = claims_reports.claims_by_cause(args.conn)
    return emit_rows(args, rows, ["cause", *GROUP_COLUMNS])


def _report_recovery(args: argparse.Namespace) -> int:
    return emit_result(args, claims_reports.recovery_summary(args.conn))


def _report_utilization(args: argparse.Namespace) -> int:
    rows = claims_reports.policy_utilization(args.conn)
    return emit_rows(args, rows, UTILIZATION_COLUMNS)


from frostline.claims_cli_claims import (  # noqa: E402
    CLAIM_COLUMNS,  # noqa: F401
    EVIDENCE_COLUMNS,  # noqa: F401
    LINE_COLUMNS,  # noqa: F401
    _claim_result,
)
from frostline.claims_cli_claims import _claim_approve as _claim_approve  # noqa: E402, PLC0414
from frostline.claims_cli_claims import _claim_close as _claim_close  # noqa: E402, PLC0414
from frostline.claims_cli_claims import _claim_create as _claim_create  # noqa: E402, PLC0414
from frostline.claims_cli_claims import _claim_deny as _claim_deny  # noqa: E402, PLC0414
from frostline.claims_cli_claims import _claim_list as _claim_list  # noqa: E402, PLC0414
from frostline.claims_cli_claims import _claim_payout as _claim_payout  # noqa: E402, PLC0414
from frostline.claims_cli_claims import _claim_review as _claim_review  # noqa: E402, PLC0414
from frostline.claims_cli_claims import _claim_show as _claim_show  # noqa: E402, PLC0414
from frostline.claims_cli_claims import _claim_submit as _claim_submit  # noqa: E402, PLC0414
from frostline.claims_cli_policies import POLICY_COLUMNS  # noqa: E402,F401
from frostline.claims_cli_policies import _policy_add as _policy_add  # noqa: E402, PLC0414
from frostline.claims_cli_policies import _policy_cancel as _policy_cancel  # noqa: E402, PLC0414
from frostline.claims_cli_policies import _policy_list as _policy_list  # noqa: E402, PLC0414
from frostline.claims_cli_policies import _policy_show as _policy_show  # noqa: E402, PLC0414
from frostline.claims_cli_policies import _policy_update as _policy_update  # noqa: E402, PLC0414
from frostline.claims_cli_register import (  # noqa: E402
    _register_claims,
    _register_evidence,
    _register_lines,
    _register_policies,
    _register_reports,
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "claims", "spoilage insurance policies and claims")
    _register_policies(leaves)
    _register_claims(leaves)
    _register_lines(leaves)
    _register_evidence(leaves)
    _register_reports(leaves)
