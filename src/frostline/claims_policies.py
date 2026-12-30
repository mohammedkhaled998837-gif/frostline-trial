"""Insurance policy registration and amendment.

Split from :mod:`frostline.claims` at the policy seam: policies are
the standing cover (cause family, deductible, aggregate limit,
validity window) that claims are filed against, and they change on
their own cadence. Re-exported from :mod:`frostline.claims` so
callers keep one import point.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.claims_common import (
    COVERAGE_KINDS,
    MAX_MONEY_CENTS,
    _audit,
    _limit_held_cents,
    _policy_dict,
    _policy_row,
    require_str,
)
from frostline.claims_schema import require_claims_schema
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.timeutil import format_date, now_ts, parse_date
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_text,
)

__all__ = ["cancel_policy", "create_policy", "get_policy", "update_policy"]


def create_policy(
    conn: sqlite3.Connection,
    *,
    code: str,
    insurer: str,
    coverage_kind: str,
    deductible_cents: int = 0,
    limit_cents: int,
    valid_from: str,
    valid_to: str,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a spoilage policy with an aggregate exact-cent limit."""
    require_claims_schema(conn)
    clean_code = require_code(require_str(code, field="policy code"), field="policy code")
    clean_insurer = require_text(
        require_str(insurer, field="insurer"), field="insurer", max_length=200
    )
    kind = require_choice(
        require_str(coverage_kind, field="coverage kind"),
        COVERAGE_KINDS,
        field="coverage kind",
    )
    deductible = require_int_range(
        deductible_cents, field="deductible", minimum=0, maximum=MAX_MONEY_CENTS
    )
    limit = require_int_range(limit_cents, field="limit", minimum=1, maximum=MAX_MONEY_CENTS)
    if deductible > limit:
        raise ValidationError(
            f"deductible {deductible} exceeds the policy limit {limit}; no claim could ever pay out"
        )
    start = parse_date(require_str(valid_from, field="valid from"), field="valid from")
    end = parse_date(require_str(valid_to, field="valid to"), field="valid to")
    if end < start:
        raise ValidationError(f"valid to {valid_to!r} is before valid from {valid_from!r}")
    with db.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM insurance_policies WHERE code = ?", (clean_code,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"insurance policy already exists: {clean_code}")
        conn.execute(
            "INSERT INTO insurance_policies (code, insurer, coverage_kind, "
            "deductible_cents, limit_cents, valid_from, valid_to, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean_code,
                clean_insurer,
                kind,
                deductible,
                limit,
                format_date(start),
                format_date(end),
                optional_text(require_str(note, field="note"), field="note"),
                now_ts(),
            ),
        )
        _audit(
            conn,
            actor,
            "claims.policy.create",
            "insurance_policy",
            clean_code,
            {"insurer": clean_insurer, "coverage_kind": kind, "limit_cents": limit},
        )
        return _policy_dict(_policy_row(conn, clean_code))


def get_policy(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    require_claims_schema(conn)
    return _policy_dict(_policy_row(conn, code))


def update_policy(
    conn: sqlite3.Connection,
    code: str,
    *,
    insurer: str | None = None,
    deductible_cents: int | None = None,
    limit_cents: int | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Amend an active policy; the limit may not drop below approvals held."""
    require_claims_schema(conn)
    with db.transaction(conn):
        row = _policy_row(conn, code)
        if row["status"] != "active":
            raise StateError(f"policy {row['code']} is cancelled and cannot be amended")
        deductible = (
            int(row["deductible_cents"])
            if deductible_cents is None
            else require_int_range(
                deductible_cents, field="deductible", minimum=0, maximum=MAX_MONEY_CENTS
            )
        )
        limit = (
            int(row["limit_cents"])
            if limit_cents is None
            else require_int_range(limit_cents, field="limit", minimum=1, maximum=MAX_MONEY_CENTS)
        )
        if deductible > limit:
            raise ValidationError(f"deductible {deductible} exceeds the policy limit {limit}")
        held = _limit_held_cents(conn, int(row["id"]))
        if limit < held:
            raise ConflictError(
                f"limit {limit} is below the {held} cents already approved "
                f"under policy {row['code']}"
            )
        conn.execute(
            "UPDATE insurance_policies SET insurer = ?, deductible_cents = ?, "
            "limit_cents = ?, note = ? WHERE id = ?",
            (
                require_text(require_str(insurer, field="insurer"), field="insurer", max_length=200)
                if insurer is not None
                else row["insurer"],
                deductible,
                limit,
                optional_text(require_str(note, field="note"), field="note")
                if note is not None
                else row["note"],
                int(row["id"]),
            ),
        )
        _audit(
            conn,
            actor,
            "claims.policy.update",
            "insurance_policy",
            row["code"],
            {"deductible_cents": deductible, "limit_cents": limit},
        )
        return _policy_dict(_policy_row(conn, str(row["code"])))


def cancel_policy(
    conn: sqlite3.Connection, code: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Cancel a policy; open claims under it still run their course."""
    require_claims_schema(conn)
    with db.transaction(conn):
        row = _policy_row(conn, code)
        if row["status"] != "active":
            raise StateError(f"policy {row['code']} is already cancelled")
        conn.execute(
            "UPDATE insurance_policies SET status = 'cancelled', cancelled_at = ? WHERE id = ?",
            (now_ts(), int(row["id"])),
        )
        _audit(conn, actor, "claims.policy.cancel", "insurance_policy", row["code"], {})
        return _policy_dict(_policy_row(conn, str(row["code"])))
