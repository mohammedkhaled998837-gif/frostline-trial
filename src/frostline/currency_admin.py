"""Currency record helpers and base/retirement administration.

Split from :mod:`frostline.currency` (which keeps registration,
listing, and the FX/billing re-exports) so each module stays
reviewable; the names here are re-exported there so callers see
one currency module.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from frostline import audit, db
from frostline.currency_schema import require_currency_schema
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import require_code

_CODE_RE = re.compile(r"^[A-Z]{3}$")

_audit = audit.entity_recorder("currency", "currency")


def _currency_code(value: str, *, field: str = "currency code") -> str:
    code = require_code(value, field=field)
    if not _CODE_RE.match(code):
        raise ValidationError(f"{field} must be a three-letter ISO code, got {value!r}")
    return code


def _currency_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    normalized = _currency_code(code)
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM currencies WHERE code = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("currency", normalized)
    return row


def _currency_dict(row: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(row)
    result["is_base"] = bool(row["is_base"])
    return result


def get_currency(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    require_currency_schema(conn)
    return _currency_dict(_currency_row(conn, code))


def set_base_currency(
    conn: sqlite3.Connection, code: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Move the base designation; existing snapshots keep their base."""
    require_currency_schema(conn)
    with db.transaction(conn):
        row = _currency_row(conn, code)
        if row["status"] != "active":
            raise StateError(f"currency {row['code']} is retired and cannot be the base")
        if row["is_base"]:
            return _currency_dict(row)
        conn.execute("UPDATE currencies SET is_base = 0 WHERE is_base = 1")
        conn.execute("UPDATE currencies SET is_base = 1 WHERE id = ?", (row["id"],))
        _audit(conn, actor, "set_base", str(row["code"]), {})
    return get_currency(conn, str(row["code"]))


def retire_currency(
    conn: sqlite3.Connection, code: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Retire a currency for new assignments and FX rates.

    The base currency cannot retire (move the designation first),
    and neither can a currency an active rate card still prices in:
    retiring it would strand that card's previews.
    """
    require_currency_schema(conn)
    with db.transaction(conn):
        row = _currency_row(conn, code)
        if row["status"] == "retired":
            raise StateError(f"currency {row['code']} is already retired")
        if row["is_base"]:
            raise StateError(f"currency {row['code']} is the base currency; set another base first")
        assigned = conn.execute(
            "SELECT COUNT(*) AS n FROM rate_card_currencies "
            "JOIN rate_cards ON rate_cards.id = rate_card_currencies.rate_card_id "
            "WHERE rate_card_currencies.currency_id = ? AND rate_cards.active = 1",
            (row["id"],),
        ).fetchone()
        if assigned is not None and int(assigned["n"]) > 0:
            raise StateError(
                f"currency {row['code']} still prices {int(assigned['n'])} active "
                "rate card(s); reassign or deactivate them first"
            )
        conn.execute(
            "UPDATE currencies SET status = 'retired', retired_at = ? WHERE id = ?",
            (now_ts(), row["id"]),
        )
        _audit(conn, actor, "retire", str(row["code"]), {})
    return get_currency(conn, str(row["code"]))
