"""Multi-currency rate cards, exact FX rates, and invoice snapshots.

Amounts stay integer minor units everywhere (``*_cents`` in the
billing tables means minor units of the invoice currency). An FX
rate is an exact rational converting major units, so converting an
amount scales by the rate and by the minor-unit exponent difference
between the two currencies, rounded half-up (away from zero) once
at the end -- never through a float.

The base currency is the reporting currency. A rate card with no
currency assignment prices in the base currency; when the currency
tables are absent entirely, or no base currency has been designated
and the card is unassigned, previews carry ``None`` currency fields
and price exactly as they did before this module existed. A card
assigned a non-base currency needs an FX rate to base covering the
period end, or the preview refuses rather than inventing a rate.

An invoice records its currency when the draft persists. The
base-currency equivalent is snapshotted at issue time, at the FX
rate covering the issue date, so draft adjustments never leave a
stale equivalent and later rate moves show up only in the
revaluation report (see ``currency_reports``).
"""

from __future__ import annotations

import sqlite3
from math import gcd
from typing import Any

from frostline import db
from frostline.currency_schema import currency_present, require_currency_schema
from frostline.errors import ConflictError, ValidationError
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    require_int_range,
    require_text,
    status_filter,
    where_clause,
)

CURRENCY_STATUSES = ("active", "retired")
# Caps keep a typo'd rate or amount from overflowing sqlite integers
# when the conversion multiplies through.
MAX_RATE_PART = 10**12
MAX_AMOUNT_MINOR = 10**15
MAX_STORABLE_MINOR = 2**63 - 1
_OPEN_END = "9999-12-31"


def base_currency(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """The designated base (reporting) currency, if one is set."""
    if not currency_present(conn):
        return None
    row = conn.execute("SELECT * FROM currencies WHERE is_base = 1").fetchone()
    return _currency_dict(row) if row is not None else None


def create_currency(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    minor_units: int = 2,
    is_base: bool = False,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a currency; optionally designate it the base currency."""
    require_currency_schema(conn)
    normalized = _currency_code(code)
    currency_name = require_text(name, field="currency name")
    units = require_int_range(minor_units, field="minor units", minimum=0, maximum=4)
    if not isinstance(is_base, bool):
        raise ValidationError(f"is_base must be true or false, got {is_base!r}")
    with db.transaction(conn):
        existing = conn.execute(
            "SELECT code FROM currencies WHERE code = ?", (normalized,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"currency {normalized} already exists")
        if is_base:
            current = base_currency(conn)
            if current is not None:
                raise ConflictError(
                    f"{current['code']} is already the base currency; "
                    "use set-base to move the designation"
                )
        conn.execute(
            "INSERT INTO currencies (code, name, minor_units, is_base, status, "
            "note, created_at) VALUES (?, ?, ?, ?, 'active', ?, ?)",
            (
                normalized,
                currency_name,
                units,
                1 if is_base else 0,
                optional_text(note, field="note"),
                now_ts(),
            ),
        )
        detail = {"name": currency_name, "minor_units": units, "is_base": is_base}
        _audit(conn, actor, "create", normalized, detail)
    return get_currency(conn, normalized)


def list_currencies(conn: sqlite3.Connection, *, status: str | None = None) -> list[dict[str, Any]]:
    require_currency_schema(conn)
    clauses, params = status_filter(status, CURRENCY_STATUSES, field="currency status")
    where = where_clause(clauses)
    rows = conn.execute(
        f"SELECT * FROM currencies {where} ORDER BY is_base DESC, code",  # noqa: S608
        params,
    ).fetchall()
    return [_currency_dict(row) for row in rows]


# Record helpers and base/retirement administration live in
# ``currency_admin`` (split for size); re-exported here so callers
# see one currency module. This import precedes the FX/billing
# re-exports below, which import these helpers from here.
from frostline.currency_admin import _CODE_RE as _CODE_RE  # noqa: E402, PLC0414
from frostline.currency_admin import _audit as _audit  # noqa: E402, PLC0414
from frostline.currency_admin import _currency_code as _currency_code  # noqa: E402, PLC0414
from frostline.currency_admin import _currency_dict as _currency_dict  # noqa: E402, PLC0414
from frostline.currency_admin import _currency_row as _currency_row  # noqa: E402, PLC0414
from frostline.currency_admin import get_currency as get_currency  # noqa: E402, PLC0414
from frostline.currency_admin import retire_currency as retire_currency  # noqa: E402, PLC0414
from frostline.currency_admin import set_base_currency as set_base_currency  # noqa: E402, PLC0414

# FX rates and conversion live in ``currency_fx`` (split for size);
# re-exported here so callers see one currency module.
from frostline.currency_fx import convert_minor as convert_minor  # noqa: E402, PLC0414
from frostline.currency_fx import create_fx_rate as create_fx_rate  # noqa: E402, PLC0414
from frostline.currency_fx import get_fx_rate as get_fx_rate  # noqa: E402, PLC0414
from frostline.currency_fx import list_fx_rates as list_fx_rates  # noqa: E402, PLC0414
from frostline.currency_fx import resolve_fx as resolve_fx  # noqa: E402, PLC0414
from frostline.currency_fx import retire_fx_rate as retire_fx_rate  # noqa: E402, PLC0414


def _reduced(numerator: int, denominator: int) -> tuple[int, int]:
    divisor = gcd(numerator, denominator)
    return numerator // divisor, denominator // divisor


# Rate-card assignment and invoice snapshots live in
# ``currency_billing`` (split for size); re-exported here so callers
# see one currency module.
__all__ = [
    "assign_rate_card_currency",
    "clear_rate_card_currency",
    "invoice_currency",
    "persist_invoice_currency",
    "preview_currency",
    "rate_card_currency",
    "snapshot_invoice_currency",
]

from frostline.currency_billing import (  # noqa: E402
    assign_rate_card_currency,
    clear_rate_card_currency,
    invoice_currency,
    persist_invoice_currency,
    preview_currency,
    rate_card_currency,
    snapshot_invoice_currency,
)
