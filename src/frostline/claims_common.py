"""Shared constants, row lookups, and presentation for claims.

The policy/claim services, the lifecycle transitions, and the
reports all read the same rows and present them the same way; that
shared ground lives here so each of those modules carries only its
own operations.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_one
from frostline.errors import NotFoundError
from frostline.numbering import next_document_number
from frostline.render import row_to_dict
from frostline.timeutil import format_date, today_utc
from frostline.validation import _require_str, actor_name, require_code

COVERAGE_KINDS = ("excursion", "equipment", "power", "other")
POLICY_STATUSES = ("active", "cancelled")
CLAIM_STATUSES = (
    "draft",
    "submitted",
    "under_review",
    "approved",
    "partially_approved",
    "denied",
    "paid",
    "closed",
)
TERMINAL_STATUSES = ("denied", "closed")
EVIDENCE_KINDS = ("excursion", "ncr", "other")

# A billion dollars in cents: beyond this a money field is a typo or
# an attack, and sums of such values would overflow SQLite integers.
MAX_MONEY_CENTS = 100_000_000_000


# The shared text guard, under the name claims callers use.
require_str = _require_str


# Statuses whose approval still consumes the aggregate policy limit.
_LIMIT_HOLDING = ("approved", "partially_approved", "paid", "closed")


def _next_number(conn: sqlite3.Connection) -> str:
    """Next ``CLM-YYYY-NNNN``, reconciled against numbers already issued."""
    return next_document_number(conn, prefix="CLM", table="insurance_claims")


def _policy_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    normalized = require_code(require_str(code, field="policy code"), field="policy code")
    row = fetch_one(conn, "SELECT * FROM insurance_policies WHERE code = ?", (normalized,))
    if row is None:
        raise NotFoundError("insurance policy", normalized)
    return row


def _claim_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = require_code(require_str(number, field="claim number"), field="claim number")
    row = fetch_one(
        conn,
        "SELECT c.*, p.code AS policy_code, p.insurer AS insurer, "
        "p.limit_cents AS policy_limit_cents "
        "FROM insurance_claims c JOIN insurance_policies p ON p.id = c.policy_id "
        "WHERE c.number = ?",
        (normalized,),
    )
    if row is None:
        raise NotFoundError("insurance claim", normalized)
    return row


def _claimed_cents(conn: sqlite3.Connection, claim_id: int) -> int:
    # Summed in Python: qty * unit_value in SQL can overflow SQLite's
    # 64-bit integers on hostile or legacy rows instead of answering.
    rows = conn.execute(
        "SELECT qty_units, unit_value_cents FROM insurance_claim_lines WHERE claim_id = ?",
        (claim_id,),
    ).fetchall()
    return sum(int(row["qty_units"]) * int(row["unit_value_cents"]) for row in rows)


def _net_claimed_cents(claimed: int, deductible: int, limit: int) -> int:
    """Most the insurer may approve: cap at the limit, then deductible."""
    return max(0, min(claimed, limit) - deductible)


def _policy_dict(row: sqlite3.Row) -> dict[str, Any]:
    entry = row_to_dict(row)
    entry["expired"] = entry["status"] == "active" and str(entry["valid_to"]) < format_date(
        today_utc()
    )
    return entry


def _claim_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    entry = row_to_dict(row)
    claimed = _claimed_cents(conn, int(row["id"]))
    deductible = int(row["deductible_cents"])
    entry["claimed_cents"] = claimed
    entry["deductible_applied_cents"] = min(deductible, claimed)
    entry["net_claimed_cents"] = _net_claimed_cents(
        claimed, deductible, int(row["policy_limit_cents"])
    )
    entry["outstanding_cents"] = int(row["approved_cents"]) - int(row["payout_cents"])
    entry["recovery_rate_bp"] = int(row["payout_cents"]) * 10000 // claimed if claimed > 0 else None
    lines = conn.execute(
        "SELECT l.*, lots.lot_code AS lot_code FROM insurance_claim_lines l "
        "LEFT JOIN lots ON lots.id = l.lot_id WHERE l.claim_id = ? ORDER BY l.id",
        (int(row["id"]),),
    ).fetchall()
    entry["lines"] = [
        {**row_to_dict(line), "line_total_cents": line["qty_units"] * line["unit_value_cents"]}
        for line in lines
    ]
    evidence = conn.execute(
        "SELECT * FROM insurance_claim_evidence WHERE claim_id = ? ORDER BY id",
        (int(row["id"]),),
    ).fetchall()
    entry["evidence"] = [row_to_dict(item) for item in evidence]
    return entry


def _audit(  # noqa: PLR0917 - mirrors audit.record's shape
    conn: sqlite3.Connection,
    actor: str | None,
    action: str,
    entity: str,
    entity_id: object,
    detail: dict[str, Any],
) -> None:
    audit.record(conn, actor_name(actor), action, entity, entity_id, detail)


def _limit_held_cents(conn: sqlite3.Connection, policy_id: int, *, exclude: int = 0) -> int:
    placeholders = ", ".join("?" for _ in _LIMIT_HOLDING)
    row = conn.execute(
        f"SELECT COALESCE(SUM(approved_cents), 0) AS total FROM insurance_claims "  # noqa: S608
        f"WHERE policy_id = ? AND status IN ({placeholders}) AND id <> ?",
        (policy_id, *_LIMIT_HOLDING, exclude),
    ).fetchone()
    return int(row["total"])
