"""Energy tariffs, cost allocation to customers, and efficiency.

A tariff is a flat cents-per-kWh price with an effective window.
Time-of-use bands are deliberately not modelled: cumulative dial
readings cannot say how much energy fell in a peak band, so pricing
bands from them would invent data. When interval metering arrives,
bands can price real segments; until then the flat rate is exact.

Allocation shares each meter's period cost across customers in
proportion to the unit-days they stored in the metered chambers,
reconstructed from the movement ledger with the same end-of-day
snapshot and per-lot zero clamp storage billing uses — a move
between chambers shifts later unit-days to the destination chamber,
and the order-shipping leg (both locations NULL) never counts.
Shares are whole cents by the largest-remainder method (floor each
share, then hand the leftover cents to the largest fractional
remainders, ties broken by customer code), so allocated cents sum
to the meter's cost exactly. Cost with no stored unit-days behind
it is reported as unallocated rather than spread over nobody.

Efficiency is milli-kWh per unit-day for metered chambers, rolled
up by chamber kind and for site meters, against the immediately
preceding period of the same length. Ratios are rounded half-up to
whole milli-kWh; the underlying consumption and unit-days are
always reported beside them so the ratio can be re-derived.
"""

from __future__ import annotations

from datetime import date

from frostline import audit
from frostline import db as db_module
from frostline.energy_allocation_sharing import Connection as Connection  # noqa: PLC0414
from frostline.energy_allocation_sharing import Record as Record  # noqa: PLC0414
from frostline.energy_schema import require_energy_schema
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import format_date, now_ts, parse_date
from frostline.validation import (
    optional_text,
    require_code,
    require_non_negative_int,
    require_text,
)


def create_tariff(
    conn: Connection,
    *,
    code: str,
    name: str,
    cents_per_kwh: int,
    effective_from: str,
    effective_to: str | None = None,
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Register a flat energy tariff with an effective window."""
    require_energy_schema(conn)
    normalized = require_code(code, field="tariff code")
    clean_name = require_text(name, field="tariff name")
    rate = require_non_negative_int(cents_per_kwh, field="cents per kWh")
    start = format_date(parse_date(effective_from, field="effective from"))
    end = ""
    if effective_to is not None and effective_to.strip():
        end = format_date(parse_date(effective_to, field="effective to"))
        if end < start:
            raise ValidationError("effective to must not be before effective from")
    with db_module.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM energy_tariffs WHERE code = ?", (normalized,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"tariff code {normalized} already exists")
        cursor = conn.execute(
            "INSERT INTO energy_tariffs (code, name, cents_per_kwh, effective_from, "
            "effective_to, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (normalized, clean_name, rate, start, end, optional_text(note, field="note"), now_ts()),
        )
        audit.record(
            conn,
            actor=actor,
            action="energy.tariff.create",
            entity="energy_tariff",
            entity_id=int(cursor.lastrowid or 0),
            detail={"code": normalized, "cents_per_kwh": rate, "effective_from": start},
        )
    return get_tariff(conn, normalized)


def get_tariff(conn: Connection, code: str) -> Record:
    require_energy_schema(conn)
    normalized = require_code(code, field="tariff code")
    row = conn.execute("SELECT * FROM energy_tariffs WHERE code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("energy tariff", normalized)
    return row_to_dict(row)


def list_tariffs(conn: Connection) -> list[Record]:
    require_energy_schema(conn)
    rows = conn.execute("SELECT * FROM energy_tariffs ORDER BY effective_from, code").fetchall()
    return [row_to_dict(row) for row in rows]


def resolve_tariff(
    conn: Connection, *, period_start: date, tariff_code: str | None = None
) -> Record:
    """Pick the tariff pricing a period, judged at its first day.

    An explicit code must cover the period start; otherwise the
    latest tariff effective on or before the start (and not yet
    ended) wins, mirroring rate-card resolution in billing.
    """
    require_energy_schema(conn)
    start = format_date(period_start)
    if tariff_code is not None:
        tariff = get_tariff(conn, tariff_code)
        if str(tariff["effective_from"]) > start or (
            tariff["effective_to"] and str(tariff["effective_to"]) < start
        ):
            raise StateError(
                f"tariff {tariff['code']} is not effective on {start} "
                f"(window {tariff['effective_from']} to {tariff['effective_to'] or 'open'})"
            )
        return tariff
    row = conn.execute(
        "SELECT * FROM energy_tariffs WHERE effective_from <= ? "
        "AND (effective_to = '' OR effective_to >= ?) "
        "ORDER BY effective_from DESC, id DESC LIMIT 1",
        (start, start),
    ).fetchone()
    if row is None:
        raise StateError(f"no energy tariff is effective on {start}")
    return row_to_dict(row)


def cost_cents(consumption_milli_kwh: int, cents_per_kwh: int) -> int:
    """Exact period cost: milli-kWh priced in cents, half-up."""
    return (consumption_milli_kwh * cents_per_kwh + 500) // 1000


# Sharing inputs live in ``energy_allocation_sharing`` (split for
# size); re-exported here so callers see one energy allocation
# module. This must precede the allocate/efficiency imports below,
# which read these names from this module.
from frostline.energy_allocation_sharing import (  # noqa: E402, I001
    _largest_remainder as _largest_remainder,  # noqa: PLC0414
)
from frostline.energy_allocation_sharing import _scope_chambers as _scope_chambers  # noqa: E402, PLC0414
from frostline.energy_allocation_sharing import _unit_days as _unit_days  # noqa: E402, PLC0414

# Cost allocation lives in ``energy_allocate`` and efficiency in
# ``energy_efficiency`` (both split for size); re-exported here so
# callers see one energy allocation module.
from frostline.energy_allocate import allocate_energy_cost  # noqa: E402
from frostline.energy_efficiency import efficiency_report  # noqa: E402

__all__ = [
    "Connection",
    "Record",
    "allocate_energy_cost",
    "cost_cents",
    "create_tariff",
    "efficiency_report",
    "get_tariff",
    "list_tariffs",
    "resolve_tariff",
]
