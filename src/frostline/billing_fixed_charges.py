"""Charges fixed at completion/departure, priced whole in previews.

Tempering jobs and dock detention settle their exact charge when
the work finishes, so a prorated preview must not split them
across rate-card segments: they join whole, taxed at the card in
force at period end, and are claimed when the invoice persists
(see ``tempering_billing`` and ``detention_billing``). Split from
``billing_extras_runs`` at the 500-line cap.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date
from typing import Any

from frostline import detention_billing, tempering_billing


def fixed_charges(
    conn: sqlite3.Connection,
    *,
    customer_id: int,
    start: date,
    end: date,
    final_bps: int,
    tax_group: Callable[[list[dict[str, Any]], date, int], int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, list[dict[str, Any]], int, int]:
    """Tempering + detention lines for the period, priced whole.

    Both charges were fixed when the work finished (job completion,
    truck departure), so neither prorates across rate-card segments;
    tax follows the card in force at period end. Returns the lines,
    the claim references for each kind, each kind's cents, and the
    tax on the combined lines.
    """
    tempering_lines, tempering_jobs = tempering_billing.tempering_charge_lines(
        conn, customer_id=customer_id, period_start=start, period_end=end
    )
    detention_lines, detention_appointments = detention_billing.detention_charge_lines(
        conn, customer_id=customer_id, period_start=start, period_end=end
    )
    fixed_lines = tempering_lines + detention_lines
    tempering_cents = sum(int(line["amount_cents"]) for line in tempering_lines)
    detention_cents = sum(int(line["amount_cents"]) for line in detention_lines)
    tax = tax_group(fixed_lines, end, final_bps) if fixed_lines else 0
    return (
        fixed_lines,
        tempering_jobs,
        tempering_cents,
        detention_appointments,
        detention_cents,
        tax,
    )
