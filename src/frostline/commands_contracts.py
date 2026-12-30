"""CLI group: contracts (customer agreements and volume rate tiers).

Examples:
    frostline contracts create ACME --valid-from 2026-01-01 \\
        --valid-to 2026-12-31 --committed-units 100 \\
        --shortfall-fee-bps 5000 --sla-reference SLA-GOLD
    frostline contracts tier add CTR-2026-0001 --min-unit-days 2000 \\
        --storage 0.08 --picking 0.25
    frostline contracts activate CTR-2026-0001
    frostline contracts report shortfall CTR-2026-0001 --month 2026-01
    frostline contracts bill-preview ACME --from 2026-01-01 --to 2026-01-31
    frostline contracts unbilled --customer ACME
    frostline contracts renew CTR-2026-0001 \\
        --valid-from 2027-01-01 --valid-to 2027-12-31

Tier rates are exact amounts parsed to cents. A tier overrides the
rate card field by field once a billing period's stored unit-days
reach its threshold; unset fields stay on the card. Settled
commitment shortfall fees join billing previews and runs as
``shortfall`` lines, charged once per contract-month (see
``shortfall_billing``); bill-preview/unbilled/billed/release are
the operator face of that machinery.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import contracts
from frostline.command_common import emit_document, group, leaf, list_handler
from frostline.contracts_common import CONTRACT_STATUSES
from frostline.money import parse_cents

CONTRACT_COLUMNS = [
    "number",
    "customer_code",
    "status",
    "valid_from",
    "valid_to",
    "committed_units_per_month",
    "shortfall_fee_bps",
    "sla_reference",
]
TIER_COLUMNS = [
    "min_unit_days",
    "storage_cents_per_unit_day",
    "receiving_cents_per_unit",
    "picking_cents_per_unit",
    "shipping_cents_per_order",
]


def _contract_result(args: argparse.Namespace, payload: dict[str, Any]) -> int:
    return emit_document(
        args,
        payload,
        exclude=("tiers",),
        sections=(("Tiers", "tiers", TIER_COLUMNS),),
    )


def _rate(value: str | None, field: str) -> int | None:
    return parse_cents(value, field=field) if value is not None else None


def _terms_kwargs(args: argparse.Namespace) -> dict[str, object]:
    """Contract terms shared by the create and update leaves."""
    return {
        "valid_from": args.valid_from,
        "valid_to": args.valid_to,
        "committed_units_per_month": args.committed_units,
        "shortfall_fee_bps": args.shortfall_fee_bps,
        "sla_reference": args.sla_reference,
        "note": args.note,
        "actor": args.actor,
    }


def _create(args: argparse.Namespace) -> int:
    return _contract_result(
        args,
        contracts.create_contract(
            args.conn,
            customer_code=args.customer,
            **_terms_kwargs(args),  # type: ignore[arg-type]
        ),
    )


_list = list_handler(
    contracts.list_contracts,
    CONTRACT_COLUMNS,
    (("customer_code", "customer"), ("status", "status")),
)


def _show(args: argparse.Namespace) -> int:
    return _contract_result(args, contracts.get_contract(args.conn, args.number))


def _update(args: argparse.Namespace) -> int:
    return _contract_result(
        args,
        contracts.update_draft(args.conn, args.number, **_terms_kwargs(args)),  # type: ignore[arg-type]
    )


def _tier_add(args: argparse.Namespace) -> int:
    return _contract_result(
        args,
        contracts.add_tier(
            args.conn,
            args.number,
            min_unit_days=args.min_unit_days,
            storage_cents_per_unit_day=_rate(args.storage, "storage rate"),
            receiving_cents_per_unit=_rate(args.receiving, "receiving rate"),
            picking_cents_per_unit=_rate(args.picking, "picking rate"),
            shipping_cents_per_order=_rate(args.shipping, "shipping rate"),
            actor=args.actor,
        ),
    )


def _tier_remove(args: argparse.Namespace) -> int:
    return _contract_result(
        args,
        contracts.remove_tier(
            args.conn, args.number, min_unit_days=args.min_unit_days, actor=args.actor
        ),
    )


def _activate(args: argparse.Namespace) -> int:
    return _contract_result(
        args, contracts.activate_contract(args.conn, args.number, actor=args.actor)
    )


def _terminate(args: argparse.Namespace) -> int:
    return _contract_result(
        args,
        contracts.terminate_contract(args.conn, args.number, reason=args.reason, actor=args.actor),
    )


def _expire(args: argparse.Namespace) -> int:
    return _contract_result(
        args,
        contracts.expire_contract(args.conn, args.number, on_date=args.on_date, actor=args.actor),
    )


def _renew(args: argparse.Namespace) -> int:
    return _contract_result(
        args,
        contracts.renew_contract(
            args.conn,
            args.number,
            valid_from=args.valid_from,
            valid_to=args.valid_to,
            actor=args.actor,
        ),
    )


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "contracts", "customer contracts and volume rate tiers")
    create = leaf(leaves, "create", "draft a contract for a customer", _create)
    create.add_argument("customer", help="customer code")
    create.add_argument("--valid-from", required=True, help="first covered date YYYY-MM-DD")
    create.add_argument("--valid-to", required=True, help="last covered date YYYY-MM-DD")
    create.add_argument(
        "--committed-units", type=int, default=0, help="committed minimum units per month"
    )
    create.add_argument(
        "--shortfall-fee-bps",
        type=int,
        default=0,
        help="shortfall fee in basis points of the storage value",
    )
    create.add_argument("--sla-reference", default="", help="SLA agreement reference")
    create.add_argument("--note", default="")
    listing = leaf(leaves, "list", "list contracts, newest window first", _list)
    listing.add_argument("--customer", help="customer code")
    listing.add_argument("--status", choices=CONTRACT_STATUSES)
    show = leaf(leaves, "show", "show a contract with its tiers", _show)
    show.add_argument("number")
    update = leaf(leaves, "update", "amend a draft contract", _update)
    update.add_argument("number")
    update.add_argument("--valid-from", help="new first covered date YYYY-MM-DD")
    update.add_argument("--valid-to", help="new last covered date YYYY-MM-DD")
    update.add_argument("--committed-units", type=int, help="new committed units per month")
    update.add_argument("--shortfall-fee-bps", type=int, help="new shortfall fee bps")
    update.add_argument("--sla-reference", help="new SLA agreement reference")
    update.add_argument("--note")
    _register_tiers(leaves)
    _register_lifecycle(leaves)
    _register_billing(leaves)


from frostline.contracts_cli_billing import EXPIRING_COLUMNS as EXPIRING_COLUMNS  # noqa: E402, PLC0414
from frostline.contracts_cli_billing import _bill_preview as _bill_preview  # noqa: E402, PLC0414
from frostline.contracts_cli_billing import _billed as _billed  # noqa: E402, PLC0414
from frostline.contracts_cli_billing import _release as _release  # noqa: E402, PLC0414
from frostline.contracts_cli_billing import _report_shortfall as _report_shortfall  # noqa: E402, PLC0414
from frostline.contracts_cli_billing import _report_summary as _report_summary  # noqa: E402, PLC0414
from frostline.contracts_cli_billing import _unbilled as _unbilled  # noqa: E402, PLC0414
from frostline.contracts_cli_register import (  # noqa: E402
    _register_billing,
    _register_lifecycle,
    _register_tiers,
)
