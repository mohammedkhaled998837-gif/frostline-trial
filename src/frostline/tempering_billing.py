"""Billing completed tempering jobs: charge once, release on void.

A completed job carries an exact ``charge_cents`` (units x rate x
started hours, computed at completion). This module turns those
charges into invoice lines and makes sure each one is charged
exactly once:

* :func:`tempering_charge_lines` is the read-only half billing
  previews call. It selects completed, positively-charged jobs whose
  ``finished_at`` date falls in the period and that hold no active
  billing link to a live invoice. A job linked only to a *void*
  invoice is billable again -- voiding is how an operator undoes a
  billing run, so the charge must come back rather than vanish.
  Failed and cancelled jobs never appear; their charge is zero or
  absent by construction, and the status filter says so explicitly.
* :func:`claim_tempering_jobs` is the write half, called by the
  shared draft-invoice persistence inside the generation
  transaction. It re-checks every job under the write lock (still
  completed, same charge, no active link to a live invoice),
  releases any stale void-invoice link, and inserts the new link.
  Any surprise raises and rolls the whole invoice back: an invoice
  that prices a job it could not claim must not exist.
* :func:`release_tempering_jobs` is the explicit operator path for
  the same release, for cleaning up after a void without waiting
  for the next billing run. It only releases links whose invoice
  is void; releasing a live invoice's jobs would let them be
  charged twice, so that is refused, not warned about.

Zero-charge completions (a zero rate was agreed) are not billable
and are never linked: there is nothing to charge, and an aging
report nagging about a $0 job would train operators to ignore it.
They are counted in previews so the operator can see they were
considered, not overlooked.

Databases predating the tempering or link tables price no tempering
lines at all (see ``tempering_billing_present``): storage billing
keeps working on an old database, and once the migrations land the
jobs that completed meanwhile are picked up by the next period that
covers their finish date -- or reported by the unbilled aging
report if that period has already been invoiced.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.billing_charge_links import Aging
from frostline.billing_rates import get_customer
from frostline.money import format_money
from frostline.tempering_billing_schema import (
    require_tempering_billing_schema,
    tempering_billing_present,
)
from frostline.timeutil import format_date, parse_date, today_utc
from frostline.validation import require_period


def tempering_charge_lines(
    conn: sqlite3.Connection,
    *,
    customer_id: int,
    period_start: date,
    period_end: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Invoice lines plus job references for a billing preview.

    Read-only and safe on a pre-tempering database (returns empty).
    The job references travel inside the preview dict so the claim
    step knows exactly which jobs the priced lines belong to.
    """
    if not tempering_billing_present(conn):
        return [], []
    rows = _billable_rows(
        conn, customer_id=customer_id, period_start=period_start, period_end=period_end
    )
    lines = [_job_line(row) for row in rows]
    jobs = [
        {
            "job_id": int(row["id"]),
            "number": str(row["number"]),
            "charge_cents": int(row["charge_cents"]),
            "finished_at": str(row["finished_at"]),
        }
        for row in rows
    ]
    return lines, jobs


def preview_tempering_billing(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    period_start: str,
    period_end: str,
) -> dict[str, Any]:
    """What the next invoice for this customer/period would charge.

    The operator-facing preview behind ``tempering bill-preview``:
    the same selection the billing preview makes, without needing a
    rate card or pricing storage alongside it.
    """
    require_tempering_billing_schema(conn)
    customer = get_customer(conn, customer_code)
    start, end = require_period(period_start, period_end)
    lines, jobs = tempering_charge_lines(
        conn, customer_id=int(customer["id"]), period_start=start, period_end=end
    )
    zero_row = conn.execute(
        "SELECT COUNT(*) AS n FROM tempering_jobs "
        "WHERE customer_id = ? AND status = 'completed' "
        "AND COALESCE(charge_cents, 0) = 0 "
        "AND substr(finished_at, 1, 10) BETWEEN ? AND ?",
        (int(customer["id"]), format_date(start), format_date(end)),
    ).fetchone()
    total = sum(int(line["amount_cents"]) for line in lines)
    return {
        "customer_code": customer["code"],
        "period_start": format_date(start),
        "period_end": format_date(end),
        "jobs": jobs,
        "lines": lines,
        "job_count": len(jobs),
        "zero_charge_jobs": int(zero_row["n"]) if zero_row is not None else 0,
        "total_cents": total,
        "total_display": format_money(total),
    }


def unbilled_tempering_jobs(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Completed, charged, unbilled jobs with an aging profile.

    Age is whole days from the finish date to ``as_of`` (today UTC
    by default); a job finished after ``as_of`` ages zero rather
    than going negative. Buckets match the returns aging report.
    """
    require_tempering_billing_schema(conn)
    as_of_day = parse_date(as_of, field="as of") if as_of else today_utc()
    customer_id = (
        int(get_customer(conn, customer_code)["id"]) if customer_code is not None else None
    )
    rows = _billable_rows(conn, customer_id=customer_id, period_start=None, period_end=None)
    aging = Aging()
    jobs: list[dict[str, Any]] = []
    total = 0
    for row in rows:
        finished_day = parse_date(str(row["finished_at"])[:10], field="finished at")
        age = max(0, (as_of_day - finished_day).days)
        charge = int(row["charge_cents"])
        aging.add(age, charge)
        total += charge
        jobs.append(
            {
                "number": str(row["number"]),
                "kind": str(row["kind"]),
                "customer_code": str(row["customer_code"]),
                "finished_at": str(row["finished_at"]),
                "age_days": age,
                "charge_cents": charge,
                "charge_display": format_money(charge),
            }
        )
    return {
        "as_of": format_date(as_of_day),
        "customer_code": customer_code.upper() if customer_code else None,
        "job_count": len(jobs),
        "total_cents": total,
        "total_display": format_money(total),
        "buckets": aging.buckets,
        "bucket_cents": aging.bucket_cents,
        "jobs": jobs,
    }


# Link claim/release/inspection lives in tempering_billing_links
# (split for size); re-exported here so existing imports work.
from frostline.tempering_billing_links import (  # noqa: E402
    billed_tempering_jobs,
    claim_tempering_jobs,
    release_tempering_jobs,
)

# Billable selection lives in tempering_billing_selection
# (split for size); re-exported here so existing imports work.
from frostline.tempering_billing_selection import (  # noqa: E402
    _BILLABLE,  # noqa: F401
    _billable_rows,
    _job_line,
)

__all__ = [
    "billed_tempering_jobs",
    "claim_tempering_jobs",
    "preview_tempering_billing",
    "release_tempering_jobs",
    "tempering_charge_lines",
    "unbilled_tempering_jobs",
]
