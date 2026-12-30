"""Customer contracts: committed volume and volume rate tiers.

A contract is the commercial agreement behind a customer's rate
card. It carries a validity window, a committed minimum volume in
units per month, an SLA reference as data, and tier rows that price
volume: when a billing period's stored unit-days reach a tier
threshold, the highest tier reached overrides the rate card field by
field (a null tier field leaves that price on the card). Below the
first threshold, or with no contract covering the whole period, the
rate card prices the period exactly as before contracts existed.

Lifecycle is ``draft -> active -> expired``, with ``cancelled`` as
the termination exit from draft or active. Only drafts can be
edited; an active contract's terms never change under an invoice
already priced from them, so a renegotiation is a renewal: a new
draft starting after the current window, copying commitment, SLA
reference, and tiers. Draft and active windows for one customer may
not overlap, which keeps "the contract for this period" unambiguous.

All money is integer cents; the shortfall fee rate is basis points.
Creation, reading, and draft amendment live in
``contracts_records``, lifecycle transitions in
``contracts_lifecycle``, and tier row writers in
``contracts_tiers``; all are re-exported here so callers see one
contracts module. Tier rate resolution lives here.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.contracts_common import CONTRACT_STATUSES, RATE_FIELDS
from frostline.contracts_schema import contracts_present
from frostline.timeutil import format_date

__all__ = [
    "CONTRACT_STATUSES",
    "RATE_FIELDS",
    "activate_contract",
    "add_tier",
    "create_contract",
    "expire_contract",
    "get_contract",
    "list_contracts",
    "price_segments",
    "remove_tier",
    "renew_contract",
    "resolve_contract_rates",
    "terminate_contract",
    "update_draft",
]


def resolve_contract_rates(
    conn: sqlite3.Connection,
    *,
    customer_id: int,
    period_start: date,
    period_end: date,
    unit_days: int,
) -> dict[str, Any] | None:
    """Tier rates for a period, or ``None`` to price from the card.

    A tier applies only when an active contract covers the whole
    period and the period's stored unit-days reach a tier threshold;
    the highest threshold reached wins. The result carries every
    rate field, with ``None`` where the tier leaves the card price
    in force. A database without contract tables resolves to
    ``None`` so rate-card billing keeps working there.
    """
    if not contracts_present(conn):
        return None
    row = conn.execute(
        "SELECT * FROM customer_contracts WHERE customer_id = ? "
        "AND status = 'active' AND valid_from <= ? AND valid_to >= ? "
        "ORDER BY valid_from DESC, id DESC LIMIT 1",
        (customer_id, format_date(period_start), format_date(period_end)),
    ).fetchone()
    if row is None:
        return None
    tier = conn.execute(
        "SELECT * FROM contract_tiers WHERE contract_id = ? "
        "AND min_unit_days <= ? ORDER BY min_unit_days DESC LIMIT 1",
        (int(row["id"]), unit_days),
    ).fetchone()
    if tier is None:
        return None
    return {
        "contract_number": row["number"],
        "tier_min_unit_days": int(tier["min_unit_days"]),
        "rates": {field: tier[field] for field in RATE_FIELDS},
    }


def price_segments(
    conn: sqlite3.Connection,
    *,
    customer_id: int,
    period_start: date,
    period_end: date,
    unit_days: int,
    segments: list[tuple[date, date, dict[str, Any]]],
) -> tuple[dict[str, Any] | None, list[tuple[date, date, dict[str, Any]]]]:
    """Apply the period's contract tier to prorated segment cards.

    The threshold reads whole-period unit-days (the plain preview's
    rule); when a tier applies, its rates override every segment's
    card field by field. Returns the pricing (or ``None``) and the
    segments to price with, so prorated and plain previews of the
    same period can never disagree about contract terms.
    """
    pricing = resolve_contract_rates(
        conn,
        customer_id=customer_id,
        period_start=period_start,
        period_end=period_end,
        unit_days=unit_days,
    )
    if pricing is None:
        return None, segments
    priced: list[tuple[date, date, dict[str, Any]]] = []
    for segment_start, segment_end, card in segments:
        priced_card = dict(card)
        for field, rate in pricing["rates"].items():
            if rate is not None:
                priced_card[field] = int(rate)
        priced.append((segment_start, segment_end, priced_card))
    return pricing, priced


# Lifecycle transitions live in contracts_lifecycle (split for size);
# re-exported here so callers see one contracts module.
from frostline.contracts_lifecycle import (  # noqa: E402
    activate_contract,
    expire_contract,
    renew_contract,
    terminate_contract,
)

# Creation, reading, and draft amendment live in contracts_records
# (split for size); re-exported here so callers see one contracts
# module.
from frostline.contracts_records import (  # noqa: E402
    create_contract,
    get_contract,
    list_contracts,
    update_draft,
)

# Tier row writers live in contracts_tiers (split for size);
# re-exported here so callers see one contracts module.
from frostline.contracts_tiers import _tier_threshold as _tier_threshold  # noqa: E402, PLC0414
from frostline.contracts_tiers import add_tier, remove_tier  # noqa: E402
