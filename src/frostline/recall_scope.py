"""Recall scope cleaning and affected-lot selection.

Split out of :mod:`frostline.recall` for size; opening a recall reads
its scope through these helpers so the criteria validated here are
exactly the criteria the affected-lot query applies.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any

from frostline.errors import ValidationError
from frostline.numbering import next_document_number
from frostline.recall_common import require_str
from frostline.timeutil import parse_date
from frostline.validation import require_code


def _next_number(conn: sqlite3.Connection) -> str:
    """Next ``REC-YYYY-NNNN``, reconciled against numbers already issued."""
    return next_document_number(conn, prefix="REC", table="recalls")


def _clean_scope(
    lot_codes: Sequence[str] | None,
    expiry_from: str,
    expiry_to: str,
    received_from: str,
    received_to: str,
) -> dict[str, Any]:
    if isinstance(lot_codes, (str, bytes)):
        raise ValidationError(
            f"lot codes must be a list of codes, got {lot_codes!r}; "
            "a bare string would be read character by character"
        )
    codes = sorted(
        {
            require_code(require_str(code, field="lot code"), field="lot code")
            for code in lot_codes or ()
        }
    )
    dates = {
        "expiry_from": require_str(expiry_from, field="expiry from"),
        "expiry_to": require_str(expiry_to, field="expiry to"),
        "received_from": require_str(received_from, field="received from"),
        "received_to": require_str(received_to, field="received to"),
    }
    scope: dict[str, Any] = {"lot_codes": codes}
    for field, value in dates.items():
        label = field.replace("_", " ")
        scope[field] = parse_date(value, field=label).isoformat() if value.strip() else ""
    for label in ("expiry", "received"):
        start, end = scope[f"{label}_from"], scope[f"{label}_to"]
        if start and end and start > end:
            raise ValidationError(f"{label} scope starts {start} after it ends {end}")
    return scope


def _affected_lots(
    conn: sqlite3.Connection, product_id: int, scope: dict[str, Any]
) -> list[sqlite3.Row]:
    clauses = ["l.product_id = ?"]
    params: list[object] = [product_id]
    if scope["lot_codes"]:
        marks = ", ".join("?" for _ in scope["lot_codes"])
        clauses.append(f"l.lot_code IN ({marks})")
        params.extend(scope["lot_codes"])
    if scope["expiry_from"] or scope["expiry_to"]:
        # An undated lot cannot be proven inside an expiry scope.
        clauses.append("l.expiry_date <> ''")
        if scope["expiry_from"]:
            clauses.append("l.expiry_date >= ?")
            params.append(scope["expiry_from"])
        if scope["expiry_to"]:
            clauses.append("l.expiry_date <= ?")
            params.append(scope["expiry_to"])
    if scope["received_from"] or scope["received_to"]:
        clauses.append("l.received_at <> ''")
        if scope["received_from"]:
            clauses.append("substr(l.received_at, 1, 10) >= ?")
            params.append(scope["received_from"])
        if scope["received_to"]:
            clauses.append("substr(l.received_at, 1, 10) <= ?")
            params.append(scope["received_to"])
    return list(
        conn.execute(
            "SELECT l.*, COALESCE((SELECT SUM(qty_units) FROM stock "  # noqa: S608
            "WHERE lot_id = l.id), 0) AS on_hand_units, "
            "COALESCE((SELECT SUM(qty_units) FROM allocations "
            "WHERE lot_id = l.id AND status = 'shipped'), 0) AS shipped_units "
            f"FROM lots l WHERE {' AND '.join(clauses)} "
            "ORDER BY l.lot_code, l.id",
            params,
        )
    )
