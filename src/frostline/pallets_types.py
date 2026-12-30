"""Pallet type registry: create, list, amend, retire.

Split from ``pallets`` at the type/movement seam; ``pallets``
re-exports these so callers keep one import. The balance model the
types feed into is documented in ``pallets``.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.pallets_common import (
    TYPE_STATUSES,
    audit_pallet_type,
    enrich_type,
    repair_pool,
    require_type,
    stock,
)
from frostline.pallets_schema import require_pallets_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
    require_text,
    where_clause,
)


def create_pallet_type(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    deposit_cents: int = 0,
    exchangeable: bool = True,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a pallet type, e.g. EUR exchange pallets at a deposit."""
    require_pallets_schema(conn)
    normalized = require_code(code, field="pallet type code")
    clean_name = require_text(name, field="pallet type name")
    deposit = require_non_negative_int(deposit_cents, field="deposit")
    if not isinstance(exchangeable, bool):
        raise ValidationError(f"exchangeable must be true or false, got {exchangeable!r}")
    if deposit and not exchangeable:
        raise ValidationError(
            "a non-exchangeable pallet type cannot carry a deposit; "
            "deposits only make sense when pallets come back"
        )
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM pallet_types WHERE code = ?", (normalized,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"pallet type code {normalized} already exists")
        cursor = conn.execute(
            "INSERT INTO pallet_types (code, name, deposit_cents, exchangeable, "
            "status, note, created_at) VALUES (?, ?, ?, ?, 'active', ?, ?)",
            (normalized, clean_name, deposit, int(exchangeable), clean_note, now_ts()),
        )
        audit_pallet_type(
            conn,
            actor,
            "create",
            int(cursor.lastrowid or 0),
            {
                "code": normalized,
                "name": clean_name,
                "deposit_cents": deposit,
                "exchangeable": exchangeable,
            },
        )
    return get_pallet_type(conn, normalized)


def get_pallet_type(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    require_pallets_schema(conn)
    return enrich_type(require_type(conn, code))


def list_pallet_types(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Pallet types by code, each with its current warehouse stock."""
    require_pallets_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(require_choice(status, TYPE_STATUSES, field="pallet type status"))
    where = where_clause(clauses)
    params.append(require_positive_int(limit, field="limit"))
    rows = conn.execute(
        f"SELECT * FROM pallet_types {where} ORDER BY code LIMIT ?",  # noqa: S608
        params,
    ).fetchall()
    records = []
    for row in rows:
        record = enrich_type(row)
        record["stock_on_hand"] = stock(conn, int(row["id"]))
        record["repair_pool"] = repair_pool(conn, int(row["id"]))
        records.append(record)
    return records


def update_pallet_type(
    conn: sqlite3.Connection,
    code: str,
    *,
    name: str | None = None,
    deposit_cents: int | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Rename a type or change its deposit.

    A deposit change revalues outstanding balances immediately,
    because liability is always balance times the current deposit;
    that is how pool operators renegotiate, and the audit entry keeps
    the old and new values. Exchangeable is fixed at creation: flipping
    it after movements exist would rewrite what those movements mean.
    """
    require_pallets_schema(conn)
    if name is None and deposit_cents is None and note is None:
        raise ValidationError("nothing to update: give a name, deposit, or note")
    clean_name = require_text(name, field="pallet type name") if name is not None else None
    deposit = (
        require_non_negative_int(deposit_cents, field="deposit")
        if deposit_cents is not None
        else None
    )
    clean_note = optional_text(note, field="note") if note is not None else None
    with db_module.transaction(conn):
        current = require_type(conn, code)
        if current["status"] == "retired":
            raise StateError(
                f"pallet type {current['code']} is retired; its terms are "
                "frozen so outstanding balances keep the deposit they "
                "were shipped under"
            )
        if deposit and not current["exchangeable"]:
            raise ValidationError(
                "a non-exchangeable pallet type cannot carry a deposit; "
                "deposits only make sense when pallets come back"
            )
        new_deposit = deposit if deposit is not None else int(current["deposit_cents"])
        conn.execute(
            "UPDATE pallet_types SET name = ?, deposit_cents = ?, note = ? WHERE id = ?",
            (
                clean_name if clean_name is not None else current["name"],
                new_deposit,
                clean_note if clean_note is not None else current["note"],
                int(current["id"]),
            ),
        )
        audit_pallet_type(
            conn,
            actor,
            "update",
            int(current["id"]),
            {
                "code": str(current["code"]),
                "deposit_cents_from": int(current["deposit_cents"]),
                "deposit_cents_to": new_deposit,
            },
        )
    return get_pallet_type(conn, str(current["code"]))


def retire_pallet_type(
    conn: sqlite3.Connection,
    code: str,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Retire a pallet type; no new movements are accepted afterwards.

    Outstanding customer balances stay on the books and in the
    liability report: retiring a type stops new exchanges, it does
    not forgive pallets customers still hold.
    """
    require_pallets_schema(conn)
    with db_module.transaction(conn):
        current = require_type(conn, code)
        if current["status"] == "retired":
            raise StateError(f"pallet type {current['code']} is already retired")
        conn.execute(
            "UPDATE pallet_types SET status = 'retired', retired_at = ? WHERE id = ?",
            (now_ts(), int(current["id"])),
        )
        audit_pallet_type(
            conn,
            actor,
            "retire",
            int(current["id"]),
            {
                "code": str(current["code"]),
                "stock_on_hand": stock(conn, int(current["id"])),
            },
        )
    return get_pallet_type(conn, str(current["code"]))
