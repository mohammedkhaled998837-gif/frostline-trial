"""Invoice tax computation under customer tax profiles.

Split from ``tax`` at the pricing seam: that module owns the
jurisdiction/rule/profile registries, this one prices invoice lines
against them and snapshots the result. ``tax`` re-exports these
functions, so callers keep one import surface.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.errors import StateError, ValidationError
from frostline.money import format_money, tax_cents
from frostline.tax_schema import tax_present
from frostline.timeutil import format_date
from frostline.validation import require_choice, require_int_range, require_positive_int

PROFILE_SELECT = (
    "SELECT customer_tax_profiles.*, customers.code AS customer_code, "
    "tax_jurisdictions.code AS jurisdiction_code, "
    "tax_jurisdictions.status AS jurisdiction_status "
    "FROM customer_tax_profiles "
    "JOIN customers ON customers.id = customer_tax_profiles.customer_id "
    "JOIN tax_jurisdictions "
    "ON tax_jurisdictions.id = customer_tax_profiles.jurisdiction_id "
)


def _resolve_rate(
    conn: sqlite3.Connection, jurisdiction_id: int, kind: str, day: str
) -> tuple[int, str] | None:
    """Active rate for a kind on a date: kind rule, then ``all`` rule."""
    for wanted, source in ((kind, "rule"), ("all", "all_rule")):
        row = conn.execute(
            "SELECT rate_bps FROM tax_rules WHERE jurisdiction_id = ? "
            "AND charge_kind = ? AND status = 'active' AND valid_from <= ? "
            "AND (valid_to = '' OR valid_to >= ?) ORDER BY valid_from DESC LIMIT 1",
            (jurisdiction_id, wanted, day, day),
        ).fetchone()
        if row is not None:
            return int(row["rate_bps"]), source
    return None


def _group_lines(lines: list[dict[str, Any]]) -> dict[str, int]:
    """Validate priced lines and group amounts by charge kind.

    Hostile shapes (bool/string amounts, non-text kinds, implausible
    totals) are typed errors here, before any profile lookup, so a
    malformed preview can never fall through to rate-card tax.
    """
    if not isinstance(lines, list):
        raise ValidationError(f"tax lines must be a list, got {lines!r}")
    grouped: dict[str, int] = {}
    for line in lines:
        if not isinstance(line, dict):
            raise ValidationError(f"tax line must be a mapping, got {line!r}")
        kind = require_choice(line.get("kind"), CHARGE_KINDS, field="charge kind")  # type: ignore[arg-type]
        amount = require_int_range(
            line.get("amount_cents"),  # type: ignore[arg-type]
            field="line amount",
            minimum=-MAX_TAXABLE_CENTS,
            maximum=MAX_TAXABLE_CENTS,
        )
        grouped[kind] = grouped.get(kind, 0) + amount
        if abs(grouped[kind]) > MAX_TAXABLE_CENTS:
            raise ValidationError(f"taxable {kind} total is implausibly large")
    return grouped


def compute_tax(
    conn: sqlite3.Connection,
    *,
    customer_id: int,
    lines: list[dict[str, Any]],
    on_date: date,
    fallback_bps: int,
) -> dict[str, Any] | None:
    """Tax priced lines under the customer's profile, if one exists.

    Returns ``None`` when the tax tables or the profile are absent --
    the caller then taxes the subtotal at the rate-card rate exactly
    as before this module existed. Otherwise lines group by charge
    kind (first-seen order) and each group taxes half-up at its
    resolved rate; a kind no active rule covers on ``on_date`` uses
    ``fallback_bps`` with source ``rate_card`` in the breakdown.
    """
    clean_customer_id = require_positive_int(customer_id, field="customer id")
    require_int_range(fallback_bps, field="fallback tax rate", minimum=0, maximum=10000)
    if not isinstance(on_date, date):
        raise ValidationError(f"tax date must be a date, got {on_date!r}")
    grouped = _group_lines(lines)
    if not tax_present(conn):
        return None
    row = conn.execute(
        PROFILE_SELECT + "WHERE customer_tax_profiles.customer_id = ?",
        (clean_customer_id,),
    ).fetchone()
    if row is None:
        return None
    day = format_date(on_date)
    jurisdiction_code = str(row["jurisdiction_code"])
    breakdown: list[dict[str, Any]] = []
    if row["exempt"]:
        expires = str(row["exemption_expires_on"])
        if day > expires:
            raise StateError(
                f"customer {row['customer_code']} exemption certificate "
                f"{row['exemption_certificate']} expired on {expires}, before the "
                f"tax date {day}; renew the certificate or clear the exemption "
                "before invoicing"
            )
        reason = f"exempt under certificate {row['exemption_certificate']} (expires {expires})"
        for kind, taxable in grouped.items():
            breakdown.append(
                {
                    "jurisdiction_code": jurisdiction_code,
                    "charge_kind": kind,
                    "taxable_cents": taxable,
                    "rate_bps": 0,
                    "tax_cents": 0,
                    "source": "exempt",
                    "reason": reason,
                }
            )
    else:
        for kind, taxable in grouped.items():
            resolved = _resolve_rate(conn, int(row["jurisdiction_id"]), kind, day)
            if resolved is None:
                rate, source = fallback_bps, "rate_card"
                reason = f"no {jurisdiction_code} rule covers {kind} on {day}"
            else:
                rate, source = resolved
                reason = ""
            breakdown.append(
                {
                    "jurisdiction_code": jurisdiction_code,
                    "charge_kind": kind,
                    "taxable_cents": taxable,
                    "rate_bps": rate,
                    "tax_cents": tax_cents(taxable, rate),
                    "source": source,
                    "reason": reason,
                }
            )
    total = sum(int(entry["tax_cents"]) for entry in breakdown)
    return {
        "jurisdiction_code": jurisdiction_code,
        "exempt": bool(row["exempt"]),
        "exemption_certificate": str(row["exemption_certificate"]),
        "exemption_expires_on": str(row["exemption_expires_on"]),
        "tax_date": day,
        "breakdown": breakdown,
        "tax_cents": total,
        "tax_display": format_money(total),
    }


def tax_for_lines(
    conn: sqlite3.Connection,
    *,
    customer_id: int,
    lines: list[dict[str, Any]],
    on_date: date,
    fallback_bps: int,
) -> tuple[int, list[dict[str, Any]], dict[str, Any] | None]:
    """Tax for one group of lines: profile rules, else the card rate.

    Returns ``(tax_cents, breakdown, computed)`` where ``computed``
    is the :func:`compute_tax` result, or ``None`` when no profile
    applied and the fallback rate taxed the group's subtotal.
    """
    computed = compute_tax(
        conn,
        customer_id=customer_id,
        lines=lines,
        on_date=on_date,
        fallback_bps=fallback_bps,
    )
    if computed is None:
        subtotal = sum(int(line["amount_cents"]) for line in lines)
        return tax_cents(subtotal, fallback_bps), [], None
    return int(computed["tax_cents"]), list(computed["breakdown"]), computed


def merge_breakdown(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Combine breakdown rows that share jurisdiction, kind, and rate.

    Prorated previews tax each segment separately; the invoice
    snapshot wants one row per kind and rate, with taxable and tax
    summed -- the tax total is unchanged, only the presentation
    merges.
    """
    merged: dict[tuple[object, ...], dict[str, Any]] = {}
    for entry in entries:
        key = (
            entry["jurisdiction_code"],
            entry["charge_kind"],
            int(entry["rate_bps"]),
            entry["source"],
            entry["reason"],
        )
        existing = merged.get(key)
        if existing is None:
            merged[key] = dict(entry)
        else:
            existing["taxable_cents"] = int(existing["taxable_cents"]) + int(entry["taxable_cents"])
            existing["tax_cents"] = int(existing["tax_cents"]) + int(entry["tax_cents"])
    return list(merged.values())


# Breakdown vocabulary/snapshot lives in ``tax_breakdown`` (split
# for size); re-exported here so callers see one tax billing module.
from frostline.tax_breakdown import CHARGE_KINDS as CHARGE_KINDS  # noqa: E402, PLC0414
from frostline.tax_breakdown import MAX_TAXABLE_CENTS as MAX_TAXABLE_CENTS  # noqa: E402, PLC0414
from frostline.tax_breakdown import TAX_SOURCES as TAX_SOURCES  # noqa: E402, PLC0414
from frostline.tax_breakdown import invoice_breakdown as invoice_breakdown  # noqa: E402, PLC0414
from frostline.tax_breakdown import persist_breakdown as persist_breakdown  # noqa: E402, PLC0414
from frostline.tax_breakdown import recompute_invoice_tax as recompute_invoice_tax  # noqa: E402, PLC0414
