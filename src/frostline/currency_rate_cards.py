"""Rate-card currency assignment.

Split from ``currency_billing`` (preview and invoice currency
snapshots); the public names are re-exported there so callers see
one module.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.currency import _currency_row, base_currency
from frostline.currency_schema import require_currency_schema
from frostline.errors import NotFoundError, StateError
from frostline.timeutil import now_ts
from frostline.validation import require_positive_int

_audit = audit.entity_recorder("rate_card", "rate_card")


def _card_currency_row(conn: sqlite3.Connection, card_id: int) -> sqlite3.Row | None:
    """The currency assigned to one rate card, if any."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT currencies.* FROM rate_card_currencies "
        "JOIN currencies ON currencies.id = rate_card_currencies.currency_id "
        "WHERE rate_card_currencies.rate_card_id = ?",
        (card_id,),
    ).fetchone()
    return row


def assign_rate_card_currency(
    conn: sqlite3.Connection,
    *,
    rate_card_id: int,
    currency_code: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Price a rate card in a currency (reassigning replaces it)."""
    require_currency_schema(conn)
    card_id = require_positive_int(rate_card_id, field="rate card id")
    with db.transaction(conn):
        card = conn.execute("SELECT id, name FROM rate_cards WHERE id = ?", (card_id,)).fetchone()
        if card is None:
            raise NotFoundError("rate card", card_id)
        currency = _currency_row(conn, currency_code)
        if currency["status"] != "active":
            raise StateError(f"currency {currency['code']} is retired; no new assignments")
        conn.execute(
            "INSERT INTO rate_card_currencies (rate_card_id, currency_id, assigned_at) "
            "VALUES (?, ?, ?) ON CONFLICT(rate_card_id) DO UPDATE SET "
            "currency_id = excluded.currency_id, assigned_at = excluded.assigned_at",
            (card_id, currency["id"], now_ts()),
        )
        _audit(conn, actor, "currency_assign", card_id, {"currency_code": currency["code"]})
    return rate_card_currency(conn, card_id)


def clear_rate_card_currency(
    conn: sqlite3.Connection, *, rate_card_id: int, actor: str | None = None
) -> dict[str, Any]:
    """Return a rate card to base-currency pricing."""
    require_currency_schema(conn)
    card_id = require_positive_int(rate_card_id, field="rate card id")
    with db.transaction(conn):
        card = conn.execute("SELECT id FROM rate_cards WHERE id = ?", (card_id,)).fetchone()
        if card is None:
            raise NotFoundError("rate card", card_id)
        conn.execute("DELETE FROM rate_card_currencies WHERE rate_card_id = ?", (card_id,))
        _audit(conn, actor, "currency_clear", card_id, {})
    return rate_card_currency(conn, card_id)


def rate_card_currency(conn: sqlite3.Connection, rate_card_id: int) -> dict[str, Any]:
    """A rate card's assigned currency, or the base it defaults to."""
    require_currency_schema(conn)
    card_id = require_positive_int(rate_card_id, field="rate card id")
    card = conn.execute("SELECT id, name FROM rate_cards WHERE id = ?", (card_id,)).fetchone()
    if card is None:
        raise NotFoundError("rate card", card_id)
    row = _card_currency_row(conn, card_id)
    base = base_currency(conn)
    return {
        "rate_card_id": card_id,
        "rate_card_name": card["name"],
        "currency_code": str(row["code"]) if row is not None else None,
        "base_currency_code": str(base["code"]) if base is not None else None,
        "effective_currency_code": (
            str(row["code"]) if row is not None else (str(base["code"]) if base else None)
        ),
    }
