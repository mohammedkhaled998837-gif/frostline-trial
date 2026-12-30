"""Contract lifecycle: activation, termination, expiry, renewal.

Split from ``contracts`` (creation, draft amendment, tiers, rate
resolution); ``contracts`` re-exports these names so callers see one
module. Every transition re-reads the contract inside its write
transaction and audits the change.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.contracts_common import (
    _audit_contract,
    _check_overlap,
    _contract_row,
    _draft_row,
    _next_number,
    _present,
    _window,
)
from frostline.contracts_schema import require_contracts_schema
from frostline.errors import StateError, ValidationError
from frostline.timeutil import format_date, now_ts, parse_date, today_utc
from frostline.validation import actor_name, require_date, require_text


def activate_contract(
    conn: sqlite3.Connection, number: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Activate a draft; overlap is re-checked inside the transaction."""
    require_contracts_schema(conn)
    with db.transaction(conn):
        row = _draft_row(conn, number, "be activated")
        _check_overlap(
            conn,
            customer_id=int(row["customer_id"]),
            valid_from=parse_date(str(row["valid_from"]), field="valid from"),
            valid_to=parse_date(str(row["valid_to"]), field="valid to"),
            exclude_id=int(row["id"]),
        )
        stamp = now_ts()
        conn.execute(
            "UPDATE customer_contracts SET status = 'active', "
            "activated_at = ?, updated_at = ? WHERE id = ?",
            (stamp, stamp, int(row["id"])),
        )
        _audit_contract(conn, actor, "activate", row["number"])
    return _present(conn, _contract_row(conn, number))


def terminate_contract(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Cancel a draft or active contract, recording why.

    Termination stops tier pricing and shortfall reporting from the
    moment it is recorded; invoices already priced are untouched.
    Expired and already-cancelled contracts are terminal.
    """
    require_contracts_schema(conn)
    cleaned = require_text(reason, field="termination reason")
    with db.transaction(conn):
        row = _contract_row(conn, number)
        if row["status"] not in ("draft", "active"):
            raise StateError(
                f"contract {row['number']} is {row['status']} and cannot be terminated"
            )
        stamp = now_ts()
        conn.execute(
            "UPDATE customer_contracts SET status = 'cancelled', "
            "terminated_at = ?, termination_reason = ?, updated_at = ? "
            "WHERE id = ?",
            (stamp, cleaned, stamp, int(row["id"])),
        )
        _audit_contract(conn, actor, "terminate", row["number"], {"reason": cleaned})
    return _present(conn, _contract_row(conn, number))


def expire_contract(
    conn: sqlite3.Connection,
    number: str,
    *,
    on_date: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Mark an active contract expired once its window has passed."""
    require_contracts_schema(conn)
    day = require_date(on_date, field="on date") if on_date is not None else today_utc()
    with db.transaction(conn):
        row = _contract_row(conn, number)
        if row["status"] != "active":
            raise StateError(
                f"contract {row['number']} is {row['status']}; only an active contract can expire"
            )
        if format_date(day) <= str(row["valid_to"]):
            raise StateError(
                f"contract {row['number']} runs to {row['valid_to']}; it cannot expire on {day}"
            )
        conn.execute(
            "UPDATE customer_contracts SET status = 'expired', updated_at = ? WHERE id = ?",
            (now_ts(), int(row["id"])),
        )
        _audit_contract(conn, actor, "expire", row["number"])
    return _present(conn, _contract_row(conn, number))


def renew_contract(
    conn: sqlite3.Connection,
    number: str,
    *,
    valid_from: str,
    valid_to: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Draft the successor to an active or expired contract.

    Commitment, shortfall rate, SLA reference, and tiers copy over;
    the new window must start after the source window ends, so a
    renewal never reprices a period the source already covers. The
    draft can still be amended before activation.
    """
    require_contracts_schema(conn)
    start, end = _window(valid_from, valid_to)
    with db.transaction(conn):
        source = _contract_row(conn, number)
        if source["status"] not in ("active", "expired"):
            raise StateError(
                f"contract {source['number']} is {source['status']}; "
                "only an active or expired contract can be renewed"
            )
        if format_date(start) <= str(source["valid_to"]):
            raise ValidationError(
                f"renewal must start after {source['number']} ends "
                f"({source['valid_to']}), got {start}"
            )
        _check_overlap(
            conn,
            customer_id=int(source["customer_id"]),
            valid_from=start,
            valid_to=end,
        )
        new_number = _next_number(conn)
        stamp = now_ts()
        cursor = conn.execute(
            "INSERT INTO customer_contracts (number, customer_id, status, "
            "valid_from, valid_to, committed_units_per_month, "
            "shortfall_fee_bps, sla_reference, note, renewed_from_id, "
            "created_by, created_at, updated_at) "
            "VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                new_number,
                int(source["customer_id"]),
                format_date(start),
                format_date(end),
                int(source["committed_units_per_month"]),
                int(source["shortfall_fee_bps"]),
                source["sla_reference"],
                source["note"],
                int(source["id"]),
                actor_name(actor),
                stamp,
                stamp,
            ),
        )
        new_id = int(cursor.lastrowid or 0)
        for tier in conn.execute(
            "SELECT * FROM contract_tiers WHERE contract_id = ? ORDER BY min_unit_days",
            (int(source["id"]),),
        ).fetchall():
            conn.execute(
                "INSERT INTO contract_tiers (contract_id, min_unit_days, "
                "storage_cents_per_unit_day, receiving_cents_per_unit, "
                "picking_cents_per_unit, shipping_cents_per_order) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    new_id,
                    int(tier["min_unit_days"]),
                    tier["storage_cents_per_unit_day"],
                    tier["receiving_cents_per_unit"],
                    tier["picking_cents_per_unit"],
                    tier["shipping_cents_per_order"],
                ),
            )
        _audit_contract(conn, actor, "renew", new_number, {"renewed_from": source["number"]})
    return _present(conn, _contract_row(conn, new_number))
