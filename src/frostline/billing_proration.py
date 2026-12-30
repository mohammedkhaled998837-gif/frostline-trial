"""Segment splitting and whole-period helpers for prorated pricing.

``billing_extras_runs.preview_charges_prorated`` splits the period
at every date where the resolved rate card changes and prices each
segment with the card in force during it. The helpers here find
those segments and price the charges that never prorate: settled
contract shortfall, fixed whole at period-end tax terms, and the
minimum-charge floor, applied once for the whole period at the
card in force at period end rather than per segment.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline import billing, shortfall_billing
from frostline.timeutil import format_date, parse_date


def _segment_boundaries(
    conn: sqlite3.Connection, customer_id: int, start: date, end: date
) -> list[date]:
    """Dates inside (start, end] where the resolved card may change.

    A card starting or ending (``effective_to`` is inclusive, so the
    change lands the day after) can change resolution; every such
    date for the customer's own cards and the default cards is a
    candidate boundary. Adjacent segments resolving to the same card
    are merged later, so extra candidates cost nothing.
    """
    rows = conn.execute(
        "SELECT effective_from, effective_to FROM rate_cards "
        "WHERE active = 1 AND (customer_id = ? OR customer_id IS NULL)",
        (customer_id,),
    ).fetchall()
    boundaries: set[date] = set()
    for row in rows:
        effective_from = parse_date(str(row["effective_from"]), field="effective from")
        if start < effective_from <= end:
            boundaries.add(effective_from)
        if row["effective_to"]:
            day_after_end = parse_date(str(row["effective_to"]), field="effective to") + timedelta(
                days=1
            )
            if start < day_after_end <= end:
                boundaries.add(day_after_end)
    return sorted(boundaries)


def _segments(
    conn: sqlite3.Connection, *, customer_code: str, start: date, end: date
) -> list[tuple[date, date, dict[str, Any]]]:
    """Period split into (segment_start, segment_end, card) triples."""
    customer = billing.get_customer(conn, customer_code)
    cuts = [start, *_segment_boundaries(conn, int(customer["id"]), start, end)]
    segments: list[tuple[date, date, dict[str, Any]]] = []
    for index, segment_start in enumerate(cuts):
        segment_end = cuts[index + 1] - timedelta(days=1) if index + 1 < len(cuts) else end
        card = billing.resolve_rate_card(
            conn, customer_code=customer_code, on_date=format_date(segment_start)
        )
        if segments and int(segments[-1][2]["id"]) == int(card["id"]):
            previous_start, _previous_end, previous_card = segments[-1]
            segments[-1] = (previous_start, segment_end, previous_card)
        else:
            segments.append((segment_start, segment_end, card))
    return segments


def _shortfall_fixed(
    conn: sqlite3.Connection,
    *,
    customer_id: int,
    start: date,
    end: date,
    final_bps: int,
    tax_group: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, int]:
    """Settled contract shortfall, priced whole at period-end tax terms.

    Like tempering and detention it is fixed when the covered
    month ends, so it never prorates across rate-card segments; it
    is claimed when the invoice persists (see shortfall_billing).
    """
    lines, months = shortfall_billing.shortfall_charge_lines(
        conn, customer_id=customer_id, period_start=start, period_end=end
    )
    cents = sum(int(line["amount_cents"]) for line in lines)
    tax = tax_group(lines, end, final_bps) if lines else 0
    return lines, months, cents, tax


def _minimum_top_up(
    lines: list[dict[str, Any]],
    *,
    subtotal: int,
    min_charge_cents: int,
    start: date,
    end: date,
    final_bps: int,
    tax_group: Any,
) -> tuple[int, int]:
    """Floor the whole invoice once, at period-end terms.

    Appends the top-up line when the subtotal is positive but
    below the minimum; returns the new subtotal and the tax on
    the top-up.
    """
    if not lines or not 0 <= subtotal < min_charge_cents:
        return subtotal, 0
    top_up = min_charge_cents - subtotal
    minimum_line = billing.charge_line(
        "minimum",
        f"Minimum charge top-up {format_date(start)} to {format_date(end)}",
        0,
        0,
        amount_cents=top_up,
    )
    lines.append(minimum_line)
    return subtotal + top_up, tax_group([minimum_line], end, final_bps)
