"""Shared contract lookups, presentation, and window guards.

Split from ``contracts`` so the lifecycle transitions in
``contracts_lifecycle`` and the reports in ``contracts_reports``
share one definition of how a contract row is found, presented,
numbered, and kept from overlapping its neighbours.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import audit
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.numbering import next_document_number
from frostline.render import row_to_dict
from frostline.timeutil import format_date
from frostline.validation import require_date, require_text

CONTRACT_STATUSES = ("draft", "active", "expired", "cancelled")
# Plausible commercial ceilings, in the spirit of the labour/claims
# caps: beyond these a value is a typo or hostile input, and letting
# it through would overflow invoice arithmetic downstream.
MAX_COMMITTED_UNITS_PER_MONTH = 100_000_000
MAX_TIER_UNIT_DAYS = 36_600_000_000
MAX_TIER_RATE_CENTS = 1_000_000
RATE_FIELDS = (
    "storage_cents_per_unit_day",
    "receiving_cents_per_unit",
    "picking_cents_per_unit",
    "shipping_cents_per_order",
)


_audit_contract = audit.entity_recorder("contract", "contract")


def _next_number(conn: sqlite3.Connection) -> str:
    """Next ``CTR-YYYY-NNNN``, reconciled against numbers already issued."""
    return next_document_number(conn, prefix="CTR", table="customer_contracts")


def _present(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(row)
    customer = conn.execute(
        "SELECT code FROM customers WHERE id = ?", (row["customer_id"],)
    ).fetchone()
    result["customer_code"] = str(customer["code"]) if customer is not None else None
    renewed_from: str | None = None
    if row["renewed_from_id"] is not None:
        source = conn.execute(
            "SELECT number FROM customer_contracts WHERE id = ?",
            (row["renewed_from_id"],),
        ).fetchone()
        renewed_from = str(source["number"]) if source is not None else None
    result["renewed_from_number"] = renewed_from
    result["tiers"] = [
        row_to_dict(tier)
        for tier in conn.execute(
            "SELECT * FROM contract_tiers WHERE contract_id = ? ORDER BY min_unit_days",
            (row["id"],),
        ).fetchall()
    ]
    return result


def _contract_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    cleaned = require_text(number, field="contract number", max_length=30).upper()
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM customer_contracts WHERE number = ?", (cleaned,)
    ).fetchone()
    if row is None:
        raise NotFoundError("contract", cleaned)
    return row


def _check_overlap(
    conn: sqlite3.Connection,
    *,
    customer_id: int,
    valid_from: date,
    valid_to: date,
    exclude_id: int | None = None,
) -> None:
    """Refuse a draft/active window overlapping another for the customer."""
    rows = conn.execute(
        "SELECT number, valid_from, valid_to FROM customer_contracts "
        "WHERE customer_id = ? AND status IN ('draft', 'active') "
        "AND valid_from <= ? AND valid_to >= ? AND id <> ?",
        (
            customer_id,
            format_date(valid_to),
            format_date(valid_from),
            exclude_id if exclude_id is not None else -1,
        ),
    ).fetchall()
    if rows:
        other = rows[0]
        raise ConflictError(
            f"contract window {valid_from} to {valid_to} overlaps "
            f"{other['number']} ({other['valid_from']} to {other['valid_to']}) "
            "for this customer"
        )


def _window(valid_from: str, valid_to: str) -> tuple[date, date]:
    start = require_date(valid_from, field="valid from")
    end = require_date(valid_to, field="valid to")
    if end < start:
        raise ValidationError(f"valid to {end} is before valid from {start}")
    return start, end


def _draft_row(conn: sqlite3.Connection, number: str, verb: str) -> sqlite3.Row:
    row = _contract_row(conn, number)
    if row["status"] != "draft":
        raise StateError(f"contract {row['number']} is {row['status']}; only a draft can {verb}")
    return row
