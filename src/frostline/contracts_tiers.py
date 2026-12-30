"""Contract volume tiers: adding and removing draft tier rows.

Split from :mod:`frostline.contracts` (which owns tier rate
resolution and re-exports these names) so each module stays
reviewable. Tiers can only change while a contract is a draft;
thresholds are unique per contract and at least one rate must be
overridden.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.contracts_common import (
    MAX_TIER_RATE_CENTS,
    MAX_TIER_UNIT_DAYS,
    _audit_contract,
    _draft_row,
)
from frostline.contracts_records import get_contract
from frostline.contracts_schema import require_contracts_schema
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.validation import require_int_range


def _tier_threshold(min_unit_days: int) -> int:
    return require_int_range(
        min_unit_days,
        field="tier threshold unit-days",
        minimum=1,
        maximum=MAX_TIER_UNIT_DAYS,
    )


def add_tier(
    conn: sqlite3.Connection,
    number: str,
    *,
    min_unit_days: int,
    storage_cents_per_unit_day: int | None = None,
    receiving_cents_per_unit: int | None = None,
    picking_cents_per_unit: int | None = None,
    shipping_cents_per_order: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Add a volume tier to a draft contract.

    At least one rate must be set; unset rates stay on the rate card
    when the tier applies. Thresholds are unique per contract.
    """
    require_contracts_schema(conn)
    threshold = _tier_threshold(min_unit_days)
    rates: dict[str, int | None] = {}
    for field, value in (
        ("storage_cents_per_unit_day", storage_cents_per_unit_day),
        ("receiving_cents_per_unit", receiving_cents_per_unit),
        ("picking_cents_per_unit", picking_cents_per_unit),
        ("shipping_cents_per_order", shipping_cents_per_order),
    ):
        rates[field] = (
            require_int_range(
                value, field=field.replace("_", " "), minimum=0, maximum=MAX_TIER_RATE_CENTS
            )
            if value is not None
            else None
        )
    if all(value is None for value in rates.values()):
        raise ValidationError("a tier must override at least one rate")
    with db.transaction(conn):
        row = _draft_row(conn, number, "gain tiers")
        existing = conn.execute(
            "SELECT id FROM contract_tiers WHERE contract_id = ? AND min_unit_days = ?",
            (int(row["id"]), threshold),
        ).fetchone()
        if existing is not None:
            raise ConflictError(
                f"contract {row['number']} already has a tier at {threshold} unit-days"
            )
        conn.execute(
            "INSERT INTO contract_tiers (contract_id, min_unit_days, "
            "storage_cents_per_unit_day, receiving_cents_per_unit, "
            "picking_cents_per_unit, shipping_cents_per_order) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                int(row["id"]),
                threshold,
                rates["storage_cents_per_unit_day"],
                rates["receiving_cents_per_unit"],
                rates["picking_cents_per_unit"],
                rates["shipping_cents_per_order"],
            ),
        )
        _audit_contract(conn, actor, "tier_add", row["number"], {"min_unit_days": threshold})
    return get_contract(conn, number)


def remove_tier(
    conn: sqlite3.Connection,
    number: str,
    *,
    min_unit_days: int,
    actor: str | None = None,
) -> dict[str, Any]:
    """Remove a tier from a draft contract by its threshold."""
    require_contracts_schema(conn)
    threshold = _tier_threshold(min_unit_days)
    with db.transaction(conn):
        row = _draft_row(conn, number, "lose tiers")
        cursor = conn.execute(
            "DELETE FROM contract_tiers WHERE contract_id = ? AND min_unit_days = ?",
            (int(row["id"]), threshold),
        )
        if cursor.rowcount == 0:
            raise NotFoundError("contract tier", f"{row['number']}@{threshold}")
        _audit_contract(conn, actor, "tier_remove", row["number"], {"min_unit_days": threshold})
    return get_contract(conn, number)
