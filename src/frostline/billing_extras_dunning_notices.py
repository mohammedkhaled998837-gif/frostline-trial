"""Recording and reading back dunning notices.

Split out of :mod:`frostline.billing_extras_dunning` (which owns the
escalation levels and the overdue work queue); the public names are
re-exported there so callers see one dunning module. A notice is
recorded against the customer's current overdue position, and the
history reads those records back newest first.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import billing, db
from frostline.billing_extras_dunning import (
    _SUGGESTED_ACTIONS,
    _audit_customer,
    _last_notice,
    _overdue_by_customer,
    dunning_level,
)
from frostline.errors import StateError
from frostline.money import format_money
from frostline.render import row_to_dict
from frostline.timeutil import (
    add_days,
    days_between,
    format_date,
    normalize_ts,
    now_ts,
    parse_date,
    today_utc,
)
from frostline.validation import (
    actor_name,
    optional_text,
    require_limit,
    require_non_negative_int,
    require_text,
    where_clause,
)


def record_dunning_notice(
    conn: sqlite3.Connection,
    customer_code: str,
    *,
    reminder_days: int,
    warning_days: int,
    final_days: int,
    cooldown_days: int,
    as_of: str | None = None,
    channel: str = "email",
    note: str = "",
    force: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Record that a dunning notice was sent to a customer.

    The escalation thresholds and ``cooldown_days`` are the site's
    collections policy and must be supplied by the caller; there are
    no built-in defaults. The level and invoice set are taken from
    the customer's current overdue position, so the record always
    matches what was chased. Refuses when nothing is overdue, and
    inside the cooldown unless ``force`` (a promised payment date
    was missed, say).
    """
    customer = billing.get_customer(conn, customer_code)
    day = parse_date(as_of, field="as of") if as_of else today_utc()
    cooldown = require_non_negative_int(cooldown_days, field="cooldown days")
    # Validate thresholds even when nothing turns out to be overdue.
    dunning_level(0, reminder_days=reminder_days, warning_days=warning_days, final_days=final_days)
    clean_channel = require_text(channel, field="channel", max_length=40).lower()
    clean_note = optional_text(note, field="note", max_length=500)
    grouped = _overdue_by_customer(conn, day)
    entry = grouped.get(int(customer["id"]))
    if entry is None:
        raise StateError(
            f"customer {customer['code']} has no overdue invoices as of {day}; "
            "there is nothing to chase"
        )
    level = dunning_level(
        int(entry["max_days_overdue"]),
        reminder_days=reminder_days,
        warning_days=warning_days,
        final_days=final_days,
    )
    if level is None:
        raise StateError(f"customer {customer['code']} is not yet at the reminder threshold")
    last = _last_notice(conn, int(customer["id"]))
    if last is not None and not force:
        last_day = parse_date(str(last["sent_at"])[:10], field="sent at")
        if days_between(last_day, day) < cooldown:
            raise StateError(
                f"customer {customer['code']} was already sent a {last['level']} notice "
                f"on {format_date(last_day)}; the {cooldown}-day cooldown runs until "
                f"{format_date(add_days(last_day, cooldown))} (pass force to override)"
            )
    numbers = [str(invoice["number"]) for invoice in entry["invoices"]]
    sent_ts = normalize_ts(format_date(day), field="sent at") if as_of else now_ts()
    with db.transaction(conn):
        cursor = conn.execute(
            "INSERT INTO dunning_notices (customer_id, level, invoice_numbers, "
            "total_overdue_cents, channel, note, sent_at, actor) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(customer["id"]),
                level,
                ",".join(numbers),
                int(entry["total_overdue_cents"]),
                clean_channel,
                clean_note,
                sent_ts,
                actor_name(actor),
            ),
        )
        notice_id = int(cursor.lastrowid or 0)
        _audit_customer(
            conn,
            actor,
            "notice",
            str(customer["code"]),
            {
                "level": level,
                "invoices": numbers,
                "total_overdue_cents": int(entry["total_overdue_cents"]),
                "channel": clean_channel,
            },
        )
    row = conn.execute("SELECT * FROM dunning_notices WHERE id = ?", (notice_id,)).fetchone()
    result = row_to_dict(row)
    result["customer_code"] = customer["code"]
    result["invoice_numbers"] = numbers
    result["total_overdue_display"] = format_money(int(entry["total_overdue_cents"]))
    result["suggested_action"] = _SUGGESTED_ACTIONS[level]
    result["reminder_days"] = reminder_days
    result["warning_days"] = warning_days
    result["final_days"] = final_days
    result["cooldown_days"] = cooldown
    return result


def dunning_history(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[object] = []
    if customer_code is not None:
        clauses.append("dunning_notices.customer_id = ?")
        params.append(int(billing.get_customer(conn, customer_code)["id"]))
    where = where_clause(clauses)
    params.append(require_limit(limit))
    rows = conn.execute(
        "SELECT dunning_notices.*, customers.code AS customer_code "  # noqa: S608
        "FROM dunning_notices JOIN customers "
        "ON customers.id = dunning_notices.customer_id "
        f"{where} ORDER BY dunning_notices.sent_at DESC, dunning_notices.id DESC LIMIT ?",
        params,
    ).fetchall()
    result = []
    for row in rows:
        entry = row_to_dict(row)
        entry["invoice_numbers"] = (
            str(row["invoice_numbers"]).split(",") if row["invoice_numbers"] else []
        )
        entry["total_overdue_display"] = format_money(int(row["total_overdue_cents"]))
        result.append(entry)
    return result
