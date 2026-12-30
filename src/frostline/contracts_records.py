"""Contract records: creation, reading, and draft amendment.

Split from ``contracts`` (tier pricing and lifecycle transitions);
``contracts`` re-exports these names so callers see one module. A
contract is created as a draft, listed and read through here, and
amended only while it stays a draft: active terms never change
under an invoice already priced from them.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.billing_rates import get_customer
from frostline.contracts_common import (
    CONTRACT_STATUSES,
    MAX_COMMITTED_UNITS_PER_MONTH,
    _audit_contract,
    _check_overlap,
    _contract_row,
    _draft_row,
    _next_number,
    _present,
    _window,
)
from frostline.contracts_schema import require_contracts_schema
from frostline.errors import ValidationError
from frostline.timeutil import format_date, now_ts, parse_date
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_date,
    require_int_range,
    where_clause,
)


def create_contract(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    valid_from: str,
    valid_to: str,
    committed_units_per_month: int = 0,
    shortfall_fee_bps: int = 0,
    sla_reference: str = "",
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Create a draft contract for a customer.

    The window may not overlap another draft or active contract for
    the same customer. Add tiers while it is a draft, then activate.
    """
    require_contracts_schema(conn)
    customer = get_customer(conn, customer_code)
    start, end = _window(valid_from, valid_to)
    committed = require_int_range(
        committed_units_per_month,
        field="committed units per month",
        minimum=0,
        maximum=MAX_COMMITTED_UNITS_PER_MONTH,
    )
    fee_bps = require_int_range(
        shortfall_fee_bps, field="shortfall fee rate", minimum=0, maximum=10000
    )
    with db.transaction(conn):
        _check_overlap(conn, customer_id=int(customer["id"]), valid_from=start, valid_to=end)
        number = _next_number(conn)
        stamp = now_ts()
        conn.execute(
            "INSERT INTO customer_contracts (number, customer_id, status, "
            "valid_from, valid_to, committed_units_per_month, "
            "shortfall_fee_bps, sla_reference, note, created_by, "
            "created_at, updated_at) "
            "VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                number,
                int(customer["id"]),
                format_date(start),
                format_date(end),
                committed,
                fee_bps,
                optional_text(sla_reference, field="SLA reference", max_length=100),
                optional_text(note, field="note"),
                actor_name(actor),
                stamp,
                stamp,
            ),
        )
        _audit_contract(conn, actor, "create", number, {"customer_code": customer["code"]})
    return get_contract(conn, number)


def get_contract(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    require_contracts_schema(conn)
    return _present(conn, _contract_row(conn, number))


def list_contracts(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """List contracts, newest window first; filter by customer/status."""
    require_contracts_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if customer_code is not None:
        clauses.append("customer_id = ?")
        params.append(int(get_customer(conn, customer_code)["id"]))
    if status is not None:
        clauses.append("status = ?")
        params.append(require_choice(status, CONTRACT_STATUSES, field="contract status"))
    where = where_clause(clauses)
    rows = conn.execute(
        f"SELECT * FROM customer_contracts {where} "  # noqa: S608 - fixed clauses
        "ORDER BY valid_from DESC, id DESC",
        params,
    ).fetchall()
    return [_present(conn, row) for row in rows]


def update_draft(
    conn: sqlite3.Connection,
    number: str,
    *,
    valid_from: str | None = None,
    valid_to: str | None = None,
    committed_units_per_month: int | None = None,
    shortfall_fee_bps: int | None = None,
    sla_reference: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Amend a draft contract; active terms are immutable."""
    require_contracts_schema(conn)
    with db.transaction(conn):
        row = _draft_row(conn, number, "be amended")
        start = require_date(valid_from, field="valid from") if valid_from is not None else None
        end = require_date(valid_to, field="valid to") if valid_to is not None else None
        new_start = start or parse_date(str(row["valid_from"]), field="valid from")
        new_end = end or parse_date(str(row["valid_to"]), field="valid to")
        if new_end < new_start:
            raise ValidationError(f"valid to {new_end} is before valid from {new_start}")
        _check_overlap(
            conn,
            customer_id=int(row["customer_id"]),
            valid_from=new_start,
            valid_to=new_end,
            exclude_id=int(row["id"]),
        )
        committed = (
            require_int_range(
                committed_units_per_month,
                field="committed units per month",
                minimum=0,
                maximum=MAX_COMMITTED_UNITS_PER_MONTH,
            )
            if committed_units_per_month is not None
            else int(row["committed_units_per_month"])
        )
        fee_bps = (
            require_int_range(
                shortfall_fee_bps, field="shortfall fee rate", minimum=0, maximum=10000
            )
            if shortfall_fee_bps is not None
            else int(row["shortfall_fee_bps"])
        )
        conn.execute(
            "UPDATE customer_contracts SET valid_from = ?, valid_to = ?, "
            "committed_units_per_month = ?, shortfall_fee_bps = ?, "
            "sla_reference = ?, note = ?, updated_at = ? WHERE id = ?",
            (
                format_date(new_start),
                format_date(new_end),
                committed,
                fee_bps,
                optional_text(sla_reference, field="SLA reference", max_length=100)
                if sla_reference is not None
                else row["sla_reference"],
                optional_text(note, field="note") if note is not None else row["note"],
                now_ts(),
                int(row["id"]),
            ),
        )
        _audit_contract(conn, actor, "update", row["number"])
    return get_contract(conn, number)
