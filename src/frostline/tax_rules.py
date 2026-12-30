"""Jurisdiction tax rules: the rates invoices price from.

Split from :mod:`frostline.tax` at the rule seam, alongside the
jurisdiction and profile siblings. A rule is a basis-point rate for
one charge kind (or ``all``) over an inclusive window inside one
jurisdiction; active rules for one kind may not overlap, and
retiring a rule stops it pricing and stops it blocking its window.
``tax`` re-exports these functions so it stays the one import
surface for the domain.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.tax_billing import CHARGE_KINDS
from frostline.tax_jurisdictions import _jurisdiction_row
from frostline.tax_schema import require_tax_schema
from frostline.timeutil import format_date, now_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_date,
    require_int_range,
    require_non_negative_int,
    where_clause,
)

RULE_KINDS = ("all", *CHARGE_KINDS)

_audit_rule = audit.entity_recorder("tax_rule", "tax.rule")

_OPEN_ENDED = "9999-12-31"


def _rule_dict(row: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(row)
    result["jurisdiction_code"] = str(row["jurisdiction_code"])
    return result


def create_rule(
    conn: sqlite3.Connection,
    *,
    jurisdiction_code: str,
    charge_kind: str,
    rate_bps: int,
    valid_from: str,
    valid_to: str = "",
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Add a rate rule; active windows for one kind may not overlap.

    The overlap check runs inside the write transaction against the
    rows as they stand, so two operators adding the same window at
    once cannot both land. An empty ``valid_to`` is open-ended.
    """
    require_tax_schema(conn)
    kind = require_choice(charge_kind, RULE_KINDS, field="charge kind")
    rate = require_int_range(rate_bps, field="tax rate", minimum=0, maximum=10000)
    start = require_date(valid_from, field="valid from")
    if valid_to == "":
        end = None
    elif isinstance(valid_to, str):
        end = require_date(valid_to, field="valid to")
    else:
        raise ValidationError(f"valid to must be a date or empty, got {valid_to!r}")
    if end is not None and end < start:
        raise ValidationError(f"valid to {end} is before valid from {start}")
    clean_note = optional_text(note, field="note")
    end_text = format_date(end) if end is not None else ""
    with db.transaction(conn):
        jurisdiction = _jurisdiction_row(conn, jurisdiction_code)
        if jurisdiction["status"] != "active":
            raise StateError(
                f"tax jurisdiction {jurisdiction['code']} is retired; "
                "new rules cannot be added to it"
            )
        clash = conn.execute(
            "SELECT id, valid_from, valid_to FROM tax_rules "
            "WHERE jurisdiction_id = ? AND charge_kind = ? AND status = 'active' "
            "AND valid_from <= ? AND (valid_to = '' OR valid_to >= ?) "
            "ORDER BY valid_from LIMIT 1",
            (
                int(jurisdiction["id"]),
                kind,
                end_text or _OPEN_ENDED,
                format_date(start),
            ),
        ).fetchone()
        if clash is not None:
            raise ConflictError(
                f"an active {kind} rule for {jurisdiction['code']} already covers "
                f"{clash['valid_from']} to {clash['valid_to'] or 'open-ended'}; "
                "retire it or choose a window that does not overlap"
            )
        cursor = conn.execute(
            "INSERT INTO tax_rules (jurisdiction_id, charge_kind, rate_bps, "
            "valid_from, valid_to, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                int(jurisdiction["id"]),
                kind,
                rate,
                format_date(start),
                end_text,
                clean_note,
                now_ts(),
            ),
        )
        rule_id = int(cursor.lastrowid or 0)
        _audit_rule(
            conn,
            actor,
            "create",
            rule_id,
            {
                "jurisdiction_code": str(jurisdiction["code"]),
                "charge_kind": kind,
                "rate_bps": rate,
                "valid_from": format_date(start),
                "valid_to": end_text,
            },
        )
    return get_rule(conn, rule_id)


def get_rule(conn: sqlite3.Connection, rule_id: int) -> dict[str, Any]:
    """One rule with its jurisdiction code."""
    require_tax_schema(conn)
    clean_id = require_non_negative_int(rule_id, field="rule id")
    row = conn.execute(
        "SELECT tax_rules.*, tax_jurisdictions.code AS jurisdiction_code "
        "FROM tax_rules JOIN tax_jurisdictions "
        "ON tax_jurisdictions.id = tax_rules.jurisdiction_id WHERE tax_rules.id = ?",
        (clean_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError("tax rule", clean_id)
    return _rule_dict(row)


def list_rules(
    conn: sqlite3.Connection,
    *,
    jurisdiction_code: str | None = None,
    charge_kind: str | None = None,
    status: str | None = None,
    on_date: str | None = None,
) -> list[dict[str, Any]]:
    """Rules by jurisdiction, kind, and window; ``on_date`` keeps covering rules."""
    require_tax_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if jurisdiction_code is not None:
        clauses.append("tax_rules.jurisdiction_id = ?")
        params.append(int(_jurisdiction_row(conn, jurisdiction_code)["id"]))
    if charge_kind is not None:
        clauses.append("tax_rules.charge_kind = ?")
        params.append(require_choice(charge_kind, RULE_KINDS, field="charge kind"))
    if status is not None:
        clauses.append("tax_rules.status = ?")
        params.append(require_choice(status, ("active", "retired"), field="rule status"))
    if on_date is not None:
        day = format_date(require_date(on_date, field="on date"))
        clauses.append(
            "tax_rules.valid_from <= ? AND (tax_rules.valid_to = '' OR tax_rules.valid_to >= ?)"
        )
        params.extend([day, day])
    where = where_clause(clauses)
    rows = conn.execute(
        "SELECT tax_rules.*, tax_jurisdictions.code AS jurisdiction_code "  # noqa: S608
        "FROM tax_rules JOIN tax_jurisdictions "
        "ON tax_jurisdictions.id = tax_rules.jurisdiction_id "
        f"{where} ORDER BY tax_jurisdictions.code, tax_rules.charge_kind, "
        "tax_rules.valid_from, tax_rules.id",
        params,
    ).fetchall()
    return [_rule_dict(row) for row in rows]


def retire_rule(
    conn: sqlite3.Connection, rule_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Retire a rule so it stops pricing and stops blocking its window.

    Invoices already priced keep their snapshotted breakdown; only
    future previews resolve without it. Retiring twice is a no-op.
    """
    require_tax_schema(conn)
    with db.transaction(conn):
        rule = get_rule(conn, rule_id)
        if rule["status"] != "retired":
            conn.execute(
                "UPDATE tax_rules SET status = 'retired', retired_at = ? WHERE id = ?",
                (now_ts(), int(rule["id"])),
            )
            _audit_rule(
                conn,
                actor,
                "retire",
                int(rule["id"]),
                {
                    "jurisdiction_code": rule["jurisdiction_code"],
                    "charge_kind": rule["charge_kind"],
                },
            )
    return get_rule(conn, rule_id)
