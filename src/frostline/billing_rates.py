"""Rate cards and billing-period parsing.

A **rate card** prices storage per unit-day plus receiving, picking,
and shipping handling. A customer-specific card beats the default
card; among cards of the same scope the one with the latest
``effective_from`` on or before the priced date wins, and the most
recently created card breaks a remaining tie. Overlapping cards are
therefore allowed but never ambiguous.

Split from ``billing`` (accrual and charge preview); ``billing``
re-exports these names so existing callers are unchanged. All money
is integer cents and tax rates are basis points.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline import audit, db
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.money import format_money
from frostline.render import row_to_dict
from frostline.timeutil import format_date, now_ts, parse_date, today_utc
from frostline.validation import (
    require_code,
    require_non_negative_int,
    require_period,
    require_text,
    where_clause,
)

# A billing period longer than this is almost certainly a typo'd year;
# rejecting it keeps a stray "2026-01-01 to 2126-01-01" from turning
# into a century of unit-days.
MAX_PERIOD_DAYS = 3662

_audit = audit.entity_recorder("rate_card", "rate_card")


def get_customer(conn: sqlite3.Connection, customer_code: str) -> dict[str, Any]:
    """Look a customer up by operator-facing code (any case)."""
    code = require_code(customer_code, field="customer code")
    row = conn.execute("SELECT * FROM customers WHERE code = ?", (code,)).fetchone()
    if row is None:
        raise NotFoundError("customer", code)
    return row_to_dict(row)


def _parse_period(period_start: str, period_end: str) -> tuple[date, date]:
    return require_period(period_start, period_end, max_days=MAX_PERIOD_DAYS)


def require_period_ended(
    period_start: str, period_end: str, *, max_days: int | None = MAX_PERIOD_DAYS
) -> tuple[date, date]:
    """Parse a billing period that has finished.

    An invoice is only for a finished period: the last day must be
    before today. Generating (plain, prorated, or through the
    billing run) for a period ending today or later would charge
    for a day that is not over yet, or days that have not come, so
    it is refused naming the last day that can be billed, yesterday.
    "Today" is the UTC date (``today_utc``), never the device clock:
    billing counts movements and shipping by the UTC date in their
    timestamps, and a billing day ends at midnight UTC. A site time
    zone is a display name only; billing by it is post-delivery.
    """
    start, end = require_period(period_start, period_end, max_days=max_days)
    today = today_utc()
    last_allowed = today - timedelta(days=1)
    if end >= today:
        raise ValidationError(
            f"cannot bill a period ending {end} because that period is not "
            f"finished yet; an invoice is only for a finished period, and the "
            f"last day that can be billed is {last_allowed} (the day before "
            f"today, {today}). Bill a period ending on or before "
            f"{last_allowed}, or preview this period as an estimate until "
            "today only"
        )
    return start, end


def preview_period(
    period_start: str, period_end: str, *, max_days: int | None = MAX_PERIOD_DAYS
) -> tuple[date, date, dict[str, Any]]:
    """Parse a preview period, capping pricing at today.

    A preview accepts an open period (ending today or later), but it
    only prices stored days until today and says so: the returned
    end is the priced end, and the fields name the estimate and the
    requested end. A period that has not started yet has nothing to
    estimate.
    """
    start, end = require_period(period_start, period_end, max_days=max_days)
    today = today_utc()
    last_allowed = today - timedelta(days=1)
    if start > today:
        raise ValidationError(
            f"cannot preview a period starting {start} because those days have "
            f"not happened yet; the last day that can be billed is "
            f"{last_allowed} (the day before today, {today}). Preview a "
            f"period that starts on or before {today}; it is priced as an "
            "estimate until today only"
        )
    priced_end = min(end, today)
    return (
        start,
        priced_end,
        {
            "estimate": end >= today,
            "estimate_through": format_date(priced_end),
            "requested_period_end": format_date(end),
            "last_billable_day": format_date(last_allowed),
        },
    )


def require_draft_issuable(*, number: str, period_end: str, created_at: str) -> None:
    """Refuse issuing a draft made before its period had finished.

    Such a draft (made before this guard existed) priced days that
    had not happened when it was created, so its amounts are
    projections. It must be cancelled and recreated for the finished
    period, even once the period is over. A draft with no billing
    period is not judged here.
    """
    if not period_end.strip():
        return
    end = parse_date(period_end, field="period end")
    today = today_utc()
    last_allowed = today - timedelta(days=1)
    created_day = parse_date(created_at[:10], field="invoice created at")
    if end >= today or created_day <= end:
        raise ValidationError(
            f"invoice {number} cannot be issued: it covers a period ending "
            f"{end} and was created {created_day}, before that period had "
            f"finished, so its amounts are projections; an invoice is only "
            f"for a finished period, and the last day that can be billed is "
            f"{last_allowed} (the day before today, {today}). Cancel (void) "
            f"this draft and recreate it for a finished period ending on or "
            f"before {last_allowed}"
        )


def _rate_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(row)
    customer_code: str | None = None
    if row["customer_id"] is not None:
        customer = conn.execute(
            "SELECT code FROM customers WHERE id = ?", (row["customer_id"],)
        ).fetchone()
        customer_code = str(customer["code"]) if customer is not None else None
    result["customer_code"] = customer_code
    result["scope"] = "customer" if customer_code is not None else "default"
    result["active"] = bool(row["active"])
    for field in (
        "storage_cents_per_unit_day",
        "receiving_cents_per_unit",
        "picking_cents_per_unit",
        "shipping_cents_per_order",
        "min_charge_cents",
    ):
        result[field.replace("_cents", "_display")] = format_money(int(row[field]))
    return result


def create_rate_card(
    conn: sqlite3.Connection,
    *,
    name: str,
    effective_from: str,
    customer_code: str | None = None,
    storage_cents_per_unit_day: int = 0,
    receiving_cents_per_unit: int = 0,
    picking_cents_per_unit: int = 0,
    shipping_cents_per_order: int = 0,
    min_charge_cents: int = 0,
    tax_rate_bps: int = 0,
    effective_to: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Create a rate card, customer-specific or the site default.

    Prices are integer cents. ``effective_to`` is inclusive; omit it
    for an open-ended card. Creating a card never edits history:
    invoices already generated keep the amounts they were built with.
    """
    card_name = require_text(name, field="rate card name")
    start = parse_date(effective_from, field="effective from")
    end_text = ""
    if effective_to is not None and effective_to.strip():
        end = parse_date(effective_to, field="effective to")
        if end < start:
            raise ValidationError(
                f"effective to {end} is before effective from {start} for rate card {card_name!r}"
            )
        end_text = format_date(end)
    prices = {
        "storage_cents_per_unit_day": require_non_negative_int(
            storage_cents_per_unit_day, field="storage rate"
        ),
        "receiving_cents_per_unit": require_non_negative_int(
            receiving_cents_per_unit, field="receiving rate"
        ),
        "picking_cents_per_unit": require_non_negative_int(
            picking_cents_per_unit, field="picking rate"
        ),
        "shipping_cents_per_order": require_non_negative_int(
            shipping_cents_per_order, field="shipping rate"
        ),
        "min_charge_cents": require_non_negative_int(min_charge_cents, field="minimum charge"),
    }
    tax_bps = require_non_negative_int(tax_rate_bps, field="tax rate")
    if tax_bps > 10000:
        raise ValidationError(f"tax rate cannot exceed 10000 bps (100%), got {tax_bps}")
    customer_id: int | None = None
    if customer_code is not None:
        customer_id = int(get_customer(conn, customer_code)["id"])
    with db.transaction(conn):
        cursor = conn.execute(
            "INSERT INTO rate_cards (customer_id, name, storage_cents_per_unit_day, "
            "receiving_cents_per_unit, picking_cents_per_unit, shipping_cents_per_order, "
            "min_charge_cents, tax_rate_bps, effective_from, effective_to, active, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
            (
                customer_id,
                card_name,
                prices["storage_cents_per_unit_day"],
                prices["receiving_cents_per_unit"],
                prices["picking_cents_per_unit"],
                prices["shipping_cents_per_order"],
                prices["min_charge_cents"],
                tax_bps,
                format_date(start),
                end_text,
                now_ts(),
            ),
        )
        card_id = int(cursor.lastrowid or 0)
        _audit(conn, actor, "create", card_id, {"name": card_name, "customer_code": customer_code})
    return get_rate_card(conn, card_id)


def get_rate_card(conn: sqlite3.Connection, rate_card_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM rate_cards WHERE id = ?", (rate_card_id,)).fetchone()
    if row is None:
        raise NotFoundError("rate card", rate_card_id)
    return _rate_dict(conn, row)


def list_rate_cards(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    default_only: bool = False,
    active_only: bool = False,
) -> list[dict[str, Any]]:
    """List rate cards, newest effective date first within each scope."""
    clauses: list[str] = []
    params: list[object] = []
    if default_only:
        clauses.append("customer_id IS NULL")
    elif customer_code is not None:
        clauses.append("customer_id = ?")
        params.append(int(get_customer(conn, customer_code)["id"]))
    if active_only:
        clauses.append("active = 1")
    where = where_clause(clauses)
    rows = conn.execute(
        f"SELECT * FROM rate_cards {where} "  # noqa: S608 - clauses are fixed strings
        "ORDER BY customer_id IS NULL, effective_from DESC, id DESC",
        params,
    ).fetchall()
    return [_rate_dict(conn, row) for row in rows]


def deactivate_rate_card(
    conn: sqlite3.Connection, rate_card_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Retire a rate card so resolution stops considering it."""
    with db.transaction(conn):
        card = get_rate_card(conn, rate_card_id)
        if not card["active"]:
            raise StateError(f"rate card {rate_card_id} ({card['name']}) is already inactive")
        conn.execute("UPDATE rate_cards SET active = 0 WHERE id = ?", (rate_card_id,))
        _audit(conn, actor, "deactivate", rate_card_id, {"name": card["name"]})
    return get_rate_card(conn, rate_card_id)


def resolve_rate_card(
    conn: sqlite3.Connection, *, customer_code: str, on_date: str | None = None
) -> dict[str, Any]:
    """Find the card that prices a customer on a date.

    Customer-specific beats default; then latest ``effective_from``
    wins; then the most recently created card. Only active cards whose
    effective window covers the date are considered.
    """
    customer = get_customer(conn, customer_code)
    day = parse_date(on_date, field="on date") if on_date else today_utc()
    row = conn.execute(
        "SELECT * FROM rate_cards WHERE active = 1 "
        "AND (customer_id = ? OR customer_id IS NULL) "
        "AND effective_from <= ? AND (effective_to = '' OR effective_to >= ?) "
        "ORDER BY customer_id IS NULL, effective_from DESC, id DESC LIMIT 1",
        (int(customer["id"]), format_date(day), format_date(day)),
    ).fetchone()
    if row is None:
        raise StateError(
            f"no active rate card covers customer {customer['code']} on {day}; "
            "create a customer or default rate card first"
        )
    return _rate_dict(conn, row)
