"""CLI leaf handlers for billing rate cards.

Split from :mod:`frostline.commands_billing` (which owns the other
billing leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import billing
from frostline.command_common import emit_result
from frostline.command_common import emit_rows as _emit_rows
from frostline.money import parse_cents


def _rate_add(args: argparse.Namespace) -> int:
    card = billing.create_rate_card(
        args.conn,
        name=args.name,
        effective_from=args.effective_from,
        effective_to=args.effective_to,
        customer_code=args.customer,
        storage_cents_per_unit_day=parse_cents(args.storage, field="storage rate"),
        receiving_cents_per_unit=parse_cents(args.receiving, field="receiving rate"),
        picking_cents_per_unit=parse_cents(args.picking, field="picking rate"),
        shipping_cents_per_order=parse_cents(args.shipping, field="shipping rate"),
        min_charge_cents=parse_cents(args.min_charge, field="minimum charge"),
        tax_rate_bps=args.tax_bps,
        actor=args.actor,
    )
    return emit_result(args, card)


def _rate_list(args: argparse.Namespace) -> int:
    cards = billing.list_rate_cards(
        args.conn,
        customer_code=args.customer,
        default_only=args.default,
        active_only=args.active,
    )
    return _emit_rows(
        args,
        cards,
        [
            "id",
            "name",
            "scope",
            "customer_code",
            "effective_from",
            "effective_to",
            "storage_display_per_unit_day",
            "tax_rate_bps",
            "active",
        ],
    )


def _rate_show(args: argparse.Namespace) -> int:
    return emit_result(args, billing.get_rate_card(args.conn, args.id))


def _rate_deactivate(args: argparse.Namespace) -> int:
    card = billing.deactivate_rate_card(args.conn, args.id, actor=args.actor)
    return emit_result(args, card)


def _rate_resolve(args: argparse.Namespace) -> int:
    card = billing.resolve_rate_card(args.conn, customer_code=args.customer, on_date=args.on)
    return emit_result(args, card)
