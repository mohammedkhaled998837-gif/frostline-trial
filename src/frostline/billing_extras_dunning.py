"""Dunning: turning the overdue view into a collections workflow.

Each customer with past-due invoices gets an escalation level from
how late their oldest invoice is (reminder, warning, final), a
suggested action, and a record of notices already sent so nobody is
chased twice inside the cooldown. The escalation thresholds and the
cooldown are the site's own collections policy: callers must supply
them explicitly, as there are no built-in defaults. Unapplied
credit is netted into the view: a customer holding enough credit to
cover the overdue balance is flagged rather than chased for money
they do not owe.
Recording and reading back notices live in
:mod:`frostline.billing_extras_dunning_notices` and are re-exported
here so callers have one import point for dunning.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import audit, billing_extras, db
from frostline.errors import ValidationError
from frostline.money import format_money
from frostline.timeutil import (
    add_days,
    days_between,
    format_date,
    parse_date,
    today_utc,
)
from frostline.validation import require_non_negative_int

DUNNING_LEVELS = ("reminder", "warning", "final")

_audit_customer = audit.entity_recorder("customer", "dunning")

_SUGGESTED_ACTIONS = {
    "reminder": "Send a friendly payment reminder with the invoice copies attached.",
    "warning": "Send a formal overdue warning and confirm a payment date by phone.",
    "final": "Send a final notice; consider suspending storage releases until paid.",
}


def dunning_level(
    days_overdue: int,
    *,
    reminder_days: int,
    warning_days: int,
    final_days: int,
) -> str | None:
    """Escalation level for an invoice ``days_overdue`` past due.

    The three thresholds are the site's collections policy and must
    be supplied by the caller; there are no built-in defaults.
    """
    if not (0 <= reminder_days <= warning_days <= final_days):
        raise ValidationError(
            "dunning thresholds must satisfy 0 <= reminder <= warning <= final, got "
            f"{reminder_days}/{warning_days}/{final_days}"
        )
    if days_overdue >= final_days:
        return "final"
    if days_overdue >= warning_days:
        return "warning"
    if days_overdue >= reminder_days:
        return "reminder"
    return None


def _overdue_by_customer(conn: sqlite3.Connection, day: date) -> dict[int, dict[str, Any]]:
    rows = conn.execute(
        "SELECT invoices.*, customers.code AS customer_code, "
        "customers.name AS customer_name, customers.email AS customer_email "
        "FROM invoices JOIN customers ON customers.id = invoices.customer_id "
        "WHERE invoices.status IN ('issued', 'overdue') "
        "AND invoices.due_at != '' AND invoices.due_at < ? "
        "AND invoices.total_cents > invoices.paid_cents "
        "ORDER BY customers.code, invoices.due_at, invoices.id",
        (format_date(day),),
    ).fetchall()
    grouped: dict[int, dict[str, Any]] = {}
    for row in rows:
        customer_id = int(row["customer_id"])
        balance = int(row["total_cents"]) - int(row["paid_cents"])
        days = days_between(parse_date(str(row["due_at"]), field="due at"), day)
        entry = grouped.setdefault(
            customer_id,
            {
                "customer_id": customer_id,
                "customer_code": str(row["customer_code"]),
                "customer_name": str(row["customer_name"]),
                "customer_email": str(row["customer_email"]),
                "invoices": [],
                "total_overdue_cents": 0,
                "max_days_overdue": 0,
            },
        )
        entry["invoices"].append(
            {
                "number": str(row["number"]),
                "due_at": str(row["due_at"]),
                "days_overdue": days,
                "balance_cents": balance,
                "balance_display": format_money(balance),
            }
        )
        entry["total_overdue_cents"] += balance
        entry["max_days_overdue"] = max(int(entry["max_days_overdue"]), days)
    return grouped


def _last_notice(conn: sqlite3.Connection, customer_id: int) -> sqlite3.Row | None:
    return db.fetch_one(
        conn,
        "SELECT * FROM dunning_notices WHERE customer_id = ? "
        "ORDER BY sent_at DESC, id DESC LIMIT 1",
        (customer_id,),
    )


def dunning_list(
    conn: sqlite3.Connection,
    *,
    reminder_days: int,
    warning_days: int,
    final_days: int,
    cooldown_days: int,
    as_of: str | None = None,
    include_suppressed: bool = False,
) -> dict[str, Any]:
    """Who needs chasing today, at what level, and who is in cooldown.

    The escalation thresholds and ``cooldown_days`` are the site's
    collections policy and must be supplied by the caller; there are
    no built-in defaults. They are echoed back in the report so the
    queue can be read against the policy that produced it.

    A customer is suppressed when a dunning notice was sent within
    ``cooldown_days`` -- chasing daily trains customers to ignore
    notices. Suppressed customers are omitted unless
    ``include_suppressed`` asks for them (flagged), so the default
    list is exactly today's work queue.
    """
    day = parse_date(as_of, field="as of") if as_of else today_utc()
    cooldown = require_non_negative_int(cooldown_days, field="cooldown days")
    # Validate thresholds even when nobody is overdue.
    dunning_level(0, reminder_days=reminder_days, warning_days=warning_days, final_days=final_days)
    entries: list[dict[str, Any]] = []
    suppressed_count = 0
    for customer_id, entry in _overdue_by_customer(conn, day).items():
        level = dunning_level(
            int(entry["max_days_overdue"]),
            reminder_days=reminder_days,
            warning_days=warning_days,
            final_days=final_days,
        )
        if level is None:
            continue
        last = _last_notice(conn, customer_id)
        last_sent = str(last["sent_at"])[:10] if last is not None else ""
        days_since = (
            days_between(parse_date(last_sent, field="sent at"), day) if last_sent else None
        )
        suppressed = days_since is not None and days_since < cooldown
        unapplied = billing_extras.unapplied_credit_cents(conn, str(entry["customer_code"]))
        net = int(entry["total_overdue_cents"]) - unapplied
        record = {
            **entry,
            "level": level,
            "suggested_action": _SUGGESTED_ACTIONS[level],
            "total_overdue_display": format_money(int(entry["total_overdue_cents"])),
            "unapplied_credit_cents": unapplied,
            "net_overdue_cents": net,
            "net_overdue_display": format_money(net),
            "covered_by_credit": net <= 0,
            "last_notice_at": last_sent,
            "last_notice_level": str(last["level"]) if last is not None else "",
            "days_since_notice": days_since,
            "suppressed": suppressed,
            "next_notice_on": (
                format_date(add_days(parse_date(last_sent, field="sent at"), cooldown))
                if suppressed and last_sent
                else ""
            ),
        }
        if suppressed and not include_suppressed:
            suppressed_count += 1
            continue
        entries.append(record)
    entries.sort(key=lambda e: (-int(e["max_days_overdue"]), str(e["customer_code"])))
    return {
        "as_of": format_date(day),
        "reminder_days": reminder_days,
        "warning_days": warning_days,
        "final_days": final_days,
        "cooldown_days": cooldown,
        "customers": entries,
        "suppressed_count": suppressed_count,
        "total_overdue_cents": sum(int(e["total_overdue_cents"]) for e in entries),
        "total_net_overdue_cents": sum(int(e["net_overdue_cents"]) for e in entries),
    }


# Recording and reading back notices live in
# billing_extras_dunning_notices (split for size), which imports
# _overdue_by_customer, _last_notice, and dunning_level from this
# module; the re-export therefore has to come after those definitions.
from frostline.billing_extras_dunning_notices import (  # noqa: E402
    dunning_history as dunning_history,  # noqa: PLC0414
)
from frostline.billing_extras_dunning_notices import (  # noqa: E402
    record_dunning_notice as record_dunning_notice,  # noqa: PLC0414
)
