"""FX rate records (split from currency).

Rate resolution and exact minor-unit conversion live in
:mod:`frostline.currency_convert`, re-exported below.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.currency import (
    _OPEN_END,
    CURRENCY_STATUSES,
    MAX_RATE_PART,
    _currency_code,
    _currency_row,
)
from frostline.currency_schema import require_currency_schema
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import format_date, now_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_date,
    require_positive_int,
    where_clause,
)


def _fx_dict(row: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(row)
    result.pop("from_currency_id", None)
    result.pop("to_currency_id", None)
    return result


_audit = audit.entity_recorder("fx_rate", "fx_rate")

_FX_SELECT = (
    "SELECT fx_rates.*, from_cur.code AS from_currency_code, "
    "to_cur.code AS to_currency_code FROM fx_rates "
    "JOIN currencies from_cur ON from_cur.id = fx_rates.from_currency_id "
    "JOIN currencies to_cur ON to_cur.id = fx_rates.to_currency_id "
)


def create_fx_rate(
    conn: sqlite3.Connection,
    *,
    from_code: str,
    to_code: str,
    rate_numerator: int,
    rate_denominator: int,
    valid_from: str,
    valid_to: str = "",
    source: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Record an exact FX rate over an inclusive date window.

    Active rates for the same ordered pair may not overlap, so a
    date always resolves to at most one direct rate; retire the old
    rate to replace it inside its window.
    """
    require_currency_schema(conn)
    numerator = require_positive_int(rate_numerator, field="rate numerator")
    denominator = require_positive_int(rate_denominator, field="rate denominator")
    if numerator > MAX_RATE_PART or denominator > MAX_RATE_PART:
        raise ValidationError(
            f"FX rate parts cannot exceed {MAX_RATE_PART}, got {numerator}/{denominator}"
        )
    start = require_date(valid_from, field="valid from")
    end_text = ""
    if valid_to != "":
        end = require_date(valid_to, field="valid to")
        if end < start:
            raise ValidationError(f"valid to {end} is before valid from {start}")
        end_text = format_date(end)
    with db.transaction(conn):
        from_row = _currency_row(conn, from_code)
        to_row = _currency_row(conn, to_code)
        if from_row["id"] == to_row["id"]:
            raise ValidationError("FX rate needs two different currencies")
        for row in (from_row, to_row):
            if row["status"] != "active":
                raise StateError(f"currency {row['code']} is retired; no new FX rates")
        overlap = conn.execute(
            "SELECT id, valid_from, valid_to FROM fx_rates "
            "WHERE from_currency_id = ? AND to_currency_id = ? AND status = 'active' "
            "AND valid_from <= ? AND (valid_to = '' OR valid_to >= ?) ORDER BY id LIMIT 1",
            (
                from_row["id"],
                to_row["id"],
                end_text or _OPEN_END,
                format_date(start),
            ),
        ).fetchone()
        if overlap is not None:
            raise ConflictError(
                f"active FX rate {overlap['id']} for {from_row['code']}->{to_row['code']} "
                f"already covers {overlap['valid_from']} to "
                f"{overlap['valid_to'] or 'open-ended'}; retire it first"
            )
        cursor = conn.execute(
            "INSERT INTO fx_rates (from_currency_id, to_currency_id, rate_numerator, "
            "rate_denominator, valid_from, valid_to, source, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)",
            (
                from_row["id"],
                to_row["id"],
                numerator,
                denominator,
                format_date(start),
                end_text,
                optional_text(source, field="source"),
                now_ts(),
            ),
        )
        rate_id = int(cursor.lastrowid or 0)
        _audit(
            conn,
            actor,
            "create",
            rate_id,
            {
                "from_currency_code": from_row["code"],
                "to_currency_code": to_row["code"],
                "rate_numerator": numerator,
                "rate_denominator": denominator,
                "valid_from": format_date(start),
                "valid_to": end_text,
            },
        )
    return get_fx_rate(conn, rate_id)


def get_fx_rate(conn: sqlite3.Connection, rate_id: int) -> dict[str, Any]:
    require_currency_schema(conn)
    checked = require_positive_int(rate_id, field="fx rate id")
    row = conn.execute(_FX_SELECT + "WHERE fx_rates.id = ?", (checked,)).fetchone()
    if row is None:
        raise NotFoundError("fx rate", checked)
    return _fx_dict(row)


def list_fx_rates(
    conn: sqlite3.Connection,
    *,
    from_code: str | None = None,
    to_code: str | None = None,
    status: str | None = None,
    on_date: str | None = None,
) -> list[dict[str, Any]]:
    require_currency_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if from_code is not None:
        clauses.append("from_cur.code = ?")
        params.append(_currency_code(from_code, field="from currency"))
    if to_code is not None:
        clauses.append("to_cur.code = ?")
        params.append(_currency_code(to_code, field="to currency"))
    if status is not None:
        clauses.append("fx_rates.status = ?")
        params.append(require_choice(status, CURRENCY_STATUSES, field="fx rate status"))
    if on_date is not None:
        day = format_date(require_date(on_date, field="on date"))
        clauses.append(
            "fx_rates.valid_from <= ? AND (fx_rates.valid_to = '' OR fx_rates.valid_to >= ?)"
        )
        params.extend([day, day])
    where = where_clause(clauses)
    rows = conn.execute(
        _FX_SELECT
        + f"{where} ORDER BY from_cur.code, to_cur.code, fx_rates.valid_from, fx_rates.id",
        params,
    ).fetchall()
    return [_fx_dict(row) for row in rows]


def retire_fx_rate(
    conn: sqlite3.Connection, rate_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    require_currency_schema(conn)
    with db.transaction(conn):
        rate = get_fx_rate(conn, rate_id)
        if rate["status"] == "retired":
            raise StateError(f"FX rate {rate_id} is already retired")
        conn.execute(
            "UPDATE fx_rates SET status = 'retired', retired_at = ? WHERE id = ?",
            (now_ts(), rate["id"]),
        )
        _audit(conn, actor, "retire", int(rate["id"]), {})
    return get_fx_rate(conn, int(rate["id"]))


# Rate resolution and conversion live in ``currency_convert``
# (split for size); re-exported here so existing imports keep working.
from frostline.currency_convert import convert_minor as convert_minor  # noqa: E402, PLC0414
from frostline.currency_convert import resolve_fx as resolve_fx  # noqa: E402, PLC0414
