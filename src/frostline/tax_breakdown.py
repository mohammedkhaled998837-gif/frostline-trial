"""Invoice tax breakdown vocabulary and snapshot persistence.

Split from :mod:`frostline.tax_billing` at the snapshot seam: this
module owns the charge-kind/source vocabulary and the
``invoice_tax_lines`` snapshot (persist, read back, and reprice a
draft from its stored rates); ``tax_billing`` keeps the pricing
computation and re-exports these names so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import ValidationError
from frostline.money import format_money, tax_cents
from frostline.render import row_to_dict
from frostline.tax_schema import tax_present
from frostline.validation import (
    require_choice,
    require_int_range,
    require_positive_int,
    require_text,
)

CHARGE_KINDS = (
    "storage",
    "receiving",
    "picking",
    "shipping",
    "minimum",
    "adjustment",
    "tempering",
    "detention",
    "shortfall",
)
TAX_SOURCES = ("rule", "all_rule", "rate_card", "exempt")

# Same plausible-money ceiling the claims domain uses; a line beyond
# it would overflow invoice storage downstream.
MAX_TAXABLE_CENTS = 100_000_000_000


def persist_breakdown(
    conn: sqlite3.Connection, invoice_id: int, breakdown: list[dict[str, Any]]
) -> None:
    """Snapshot a computed breakdown onto a persisting invoice.

    Call inside the invoice transaction. A no-op when the tax tables
    are absent, which can only happen when no profile priced the
    invoice and the breakdown is empty anyway.
    """
    if not isinstance(breakdown, list):
        raise ValidationError(f"tax breakdown must be a list, got {breakdown!r}")
    if not breakdown or not tax_present(conn):
        return
    clean_invoice_id = require_positive_int(invoice_id, field="invoice id")
    for entry in breakdown:
        if not isinstance(entry, dict):
            raise ValidationError(f"tax breakdown entry must be a mapping, got {entry!r}")
        conn.execute(
            "INSERT INTO invoice_tax_lines (invoice_id, jurisdiction_code, "
            "charge_kind, taxable_cents, rate_bps, tax_cents, source, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean_invoice_id,
                require_text(entry.get("jurisdiction_code"), field="jurisdiction code"),  # type: ignore[arg-type]
                require_choice(entry.get("charge_kind"), CHARGE_KINDS, field="charge kind"),  # type: ignore[arg-type]
                require_int_range(
                    entry.get("taxable_cents"),  # type: ignore[arg-type]
                    field="taxable amount",
                    minimum=-MAX_TAXABLE_CENTS,
                    maximum=MAX_TAXABLE_CENTS,
                ),
                require_int_range(
                    entry.get("rate_bps"),  # type: ignore[arg-type]
                    field="tax rate",
                    minimum=0,
                    maximum=10000,
                ),
                require_int_range(
                    entry.get("tax_cents"),  # type: ignore[arg-type]
                    field="tax amount",
                    minimum=-MAX_TAXABLE_CENTS,
                    maximum=MAX_TAXABLE_CENTS,
                ),
                require_choice(entry.get("source"), TAX_SOURCES, field="tax source"),  # type: ignore[arg-type]
                entry.get("reason") if isinstance(entry.get("reason"), str) else "",
            ),
        )


def invoice_breakdown(conn: sqlite3.Connection, invoice_id: int) -> list[dict[str, Any]]:
    """Snapshotted per-kind tax rows for one invoice, oldest first."""
    clean_invoice_id = require_positive_int(invoice_id, field="invoice id")
    if not tax_present(conn):
        return []
    rows = conn.execute(
        "SELECT * FROM invoice_tax_lines WHERE invoice_id = ? ORDER BY id",
        (clean_invoice_id,),
    ).fetchall()
    result = []
    for row in rows:
        entry = row_to_dict(row)
        entry["taxable_display"] = format_money(int(row["taxable_cents"]))
        entry["tax_display"] = format_money(int(row["tax_cents"]))
        result.append(entry)
    return result


def recompute_invoice_tax(conn: sqlite3.Connection, invoice_id: int) -> int | None:
    """Reprice a draft's tax from its snapshotted per-kind rates.

    Draft adjustments change line amounts; the rates that priced the
    invoice must not drift with today's rules, so each kind regroups
    from the current lines and taxes at its stored rate (exempt rows
    stay at zero). A kind with no stored row -- an adjustment added
    to an invoice that had none -- taxes at the stored ``all``-rule
    rate, else any stored rate-card rate, else zero, and gains a
    breakdown row so the snapshot stays complete. Returns the new
    tax total, or ``None`` when the invoice has no breakdown and the
    caller should use its legacy rate. Call inside a transaction.
    """
    clean_invoice_id = require_positive_int(invoice_id, field="invoice id")
    if not tax_present(conn):
        return None
    stored = conn.execute(
        "SELECT * FROM invoice_tax_lines WHERE invoice_id = ? ORDER BY id",
        (clean_invoice_id,),
    ).fetchall()
    if not stored:
        return None
    grouped: dict[str, int] = {}
    for line in conn.execute(
        "SELECT kind, amount_cents FROM invoice_lines WHERE invoice_id = ? ORDER BY id",
        (clean_invoice_id,),
    ):
        kind = str(line["kind"])
        grouped[kind] = grouped.get(kind, 0) + int(line["amount_cents"])
    rates: dict[str, sqlite3.Row] = {}
    for entry in stored:
        rates.setdefault(str(entry["charge_kind"]), entry)
    # A kind the invoice did not originally carry (a draft
    # adjustment, say) taxes at the jurisdiction's ``all`` rate when
    # one priced this invoice, else at any stored rate-card rate.
    fallback = next(
        (
            int(entry["rate_bps"])
            for source in ("all_rule", "rate_card")
            for entry in stored
            if entry["source"] == source
        ),
        0,
    )
    total = 0
    seen: set[str] = set()
    for kind, taxable in grouped.items():
        seen.add(kind)
        entry = rates.get(kind)
        if entry is None:
            template = stored[0]
            rate = 0 if template["source"] == "exempt" else fallback
            source = "exempt" if template["source"] == "exempt" else "rate_card"
            tax = tax_cents(taxable, rate)
            conn.execute(
                "INSERT INTO invoice_tax_lines (invoice_id, jurisdiction_code, "
                "charge_kind, taxable_cents, rate_bps, tax_cents, source, reason) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    clean_invoice_id,
                    str(template["jurisdiction_code"]),
                    kind,
                    taxable,
                    rate,
                    tax,
                    source,
                    str(template["reason"]),
                ),
            )
        else:
            tax = tax_cents(taxable, int(entry["rate_bps"]))
            conn.execute(
                "UPDATE invoice_tax_lines SET taxable_cents = ?, tax_cents = ? WHERE id = ?",
                (taxable, tax, int(entry["id"])),
            )
        total += tax
    # Kinds whose lines were fully adjusted away keep a zeroed row so
    # the snapshot still explains the invoice's tax history.
    for kind, entry in rates.items():
        if kind not in seen:
            conn.execute(
                "UPDATE invoice_tax_lines SET taxable_cents = 0, tax_cents = 0 WHERE id = ?",
                (int(entry["id"]),),
            )
    return total
