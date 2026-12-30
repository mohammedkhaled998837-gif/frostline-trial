"""Scheduled report subscriptions: who gets which report, when.

A subscription records an intent -- "the occupancy report, weekly
on Mondays at 06:00 UTC, as CSV, to these people" -- plus the
schedule state to act on it. Frostline does not send mail itself:
an operator script (cron, a timer, a human with a checklist) polls
:func:`due_subscriptions`, produces the report with the existing
``report`` commands, sends it however the site sends things, and
calls :func:`mark_run` to ledger what was covered. That split
keeps credentials and transport out of the warehouse database
while the schedule and the evidence live in it. The due list and
ledger live in ``report_subscriptions_runs`` and the calendar
arithmetic in ``report_subscriptions_schedule``; both are
re-exported here so callers have one import.

Scheduling rules, all in UTC:

- ``daily`` is due every day at ``send_time``; ``weekly`` on the
  chosen weekday (0 = Monday .. 6 = Sunday); ``monthly`` on the
  chosen day of month, clamped to the month's last day (the 31st
  is month-end in February, the 30th in April, and so on).
- ``next_due_at`` is maintained on the row: set at creation to the
  first scheduled moment after creation (or after ``start_on``,
  when given), advanced by :func:`mark_run`, and recomputed from
  the resume moment by :func:`resume_subscription`. Periods that
  pass while a subscription is paused are skipped, not caught up,
  and resuming never reschedules a period the ledger covers.

Every mutation is audited (``report_subscription.*``) inside the
same transaction as the change it describes.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, time, timedelta, timezone
from typing import Any

from frostline import audit
from frostline.db import fetch_one, transaction
from frostline.errors import ConflictError, ValidationError
from frostline.report_subscriptions_common import (
    clean_recipients,
    moment,
    present_subscription,
    subscription_row,
)
from frostline.report_subscriptions_runs import (
    due_subscriptions,
    list_runs,
    mark_run,
)
from frostline.report_subscriptions_schedule import (
    CADENCES,
    FORMATS,
    MAX_RECIPIENTS,
    REPORT_KINDS,
    SUBSCRIPTION_STATUSES,
    clean_schedule,
    clean_send_time,
    next_due_after,
    period_for_due,
)
from frostline.report_subscriptions_schema import require_report_subscriptions_schema
from frostline.timeutil import format_ts
from frostline.validation import (
    actor_name,
    require_choice,
    require_date,
    require_pagination,
    require_text,
)
from frostline.validation_query import presented_choice_page

UTC = timezone.utc

_audit = audit.entity_recorder("report_subscription", "report_subscription")

__all__ = [
    "CADENCES",
    "FORMATS",
    "MAX_RECIPIENTS",
    "REPORT_KINDS",
    "SUBSCRIPTION_STATUSES",
    "create_subscription",
    "due_subscriptions",
    "get_subscription",
    "list_runs",
    "list_subscriptions",
    "mark_run",
    "next_due_after",
    "pause_subscription",
    "period_for_due",
    "resume_subscription",
]


def create_subscription(
    conn: sqlite3.Connection,
    *,
    name: str,
    report_kind: str,
    cadence: str,
    recipients: tuple[str, ...] | list[str],
    format: str = "json",  # noqa: A002 - mirrors the --format flag name
    weekday: int | None = None,
    day_of_month: int | None = None,
    send_time: str = "06:00",
    start_on: str | None = None,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a subscription and compute its first due moment.

    ``at`` is the creation moment (default now) and ``start_on``
    the earliest date a run may fall due; both exist so operators
    can stage a subscription ahead of its first period.
    """
    require_report_subscriptions_schema(conn)
    # Spacing variants are the same subscription: collapse internal
    # whitespace so "morning  occupancy" cannot evade the unique
    # name, and refuse control characters outright.
    cleaned_name = " ".join(require_text(name, field="name", max_length=120).split())
    if any(ord(char) < 32 or ord(char) == 127 for char in cleaned_name):
        raise ValidationError(f"name must be printable text, got {name!r}")
    cleaned_kind = require_choice(report_kind, REPORT_KINDS, field="report_kind")
    cleaned_cadence = require_choice(cadence, CADENCES, field="cadence")
    cleaned_format = require_choice(format, FORMATS, field="format")
    clean_weekday, clean_day = clean_schedule(cleaned_cadence, weekday, day_of_month)
    send = clean_send_time(send_time)
    send_text = send.strftime("%H:%M")
    cleaned_recipients = clean_recipients(recipients)
    created = moment(at, field="at")
    bound = created
    if start_on is not None:
        first_day = require_date(start_on, field="start_on")
        try:
            staged = datetime.combine(first_day, time.min, tzinfo=UTC) - timedelta(seconds=1)
        except OverflowError:
            staged = bound  # start_on is the first representable day
        bound = max(bound, staged)
    next_due = next_due_after(
        cleaned_cadence,
        after=bound,
        send_time=send_text,
        weekday=clean_weekday,
        day_of_month=clean_day,
    )
    stamp = format_ts(created)
    next_due_text = format_ts(next_due)
    with transaction(conn):
        clash = fetch_one(
            conn,
            "SELECT id FROM report_subscriptions WHERE name = ? COLLATE NOCASE",
            (cleaned_name,),
        )
        if clash is not None:
            raise ConflictError(f"a report subscription named {cleaned_name!r} already exists")
        by = actor_name(actor)
        cursor = conn.execute(
            "INSERT INTO report_subscriptions (name, report_kind, cadence, weekday, "
            "day_of_month, send_time, format, recipients, next_due_at, created_at, "
            "created_by, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned_name,
                cleaned_kind,
                cleaned_cadence,
                clean_weekday,
                clean_day,
                send_text,
                cleaned_format,
                ",".join(cleaned_recipients),
                next_due_text,
                stamp,
                by,
                stamp,
                by,
            ),
        )
        subscription_id = int(cursor.lastrowid or 0)
        payload = {
            "name": cleaned_name,
            "report_kind": cleaned_kind,
            "cadence": cleaned_cadence,
            "format": cleaned_format,
            "recipients": cleaned_recipients,
            "next_due_at": next_due_text,
        }
        _audit(conn, actor, "created", subscription_id, payload)
        row = subscription_row(conn, subscription_id)
    return present_subscription(row)


def get_subscription(conn: sqlite3.Connection, subscription_id: int) -> dict[str, Any]:
    """One subscription by id."""
    require_report_subscriptions_schema(conn)
    return present_subscription(subscription_row(conn, subscription_id))


def list_subscriptions(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    report_kind: str | None = None,
    cadence: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Subscriptions by name, optionally filtered."""
    require_report_subscriptions_schema(conn)
    require_pagination(limit, offset)
    return presented_choice_page(
        conn,
        "SELECT * FROM report_subscriptions",
        (
            ("status", status, SUBSCRIPTION_STATUSES, "status"),
            ("report_kind", report_kind, REPORT_KINDS, "report_kind"),
            ("cadence", cadence, CADENCES, "cadence"),
        ),
        order_by="name COLLATE NOCASE",
        limit=limit,
        offset=offset,
        present=present_subscription,
    )


# Pause/resume live in ``report_subscriptions_lifecycle`` (split
# for size); re-exported here so callers have one import.
from frostline.report_subscriptions_lifecycle import (  # noqa: E402
    pause_subscription,
    resume_subscription,
)
