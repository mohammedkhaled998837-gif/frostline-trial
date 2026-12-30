"""Pause and resume for scheduled report subscriptions (split).

Split out of ``report_subscriptions`` for size; re-exported there
so callers have one import. Pausing keeps the ledger and next due
moment; resuming recomputes the next due moment strictly after the
resume moment, skipping periods that passed while paused and never
rescheduling a period the ledger already covers.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import ValidationError
from frostline.report_subscriptions_common import (
    moment,
    present_subscription,
    subscription_row,
)
from frostline.report_subscriptions_runs import last_period_end
from frostline.report_subscriptions_schedule import clean_send_time, next_due_after
from frostline.report_subscriptions_schema import require_report_subscriptions_schema
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import actor_name

UTC = timezone.utc

_audit = audit.entity_recorder("report_subscription", "report_subscription")


def pause_subscription(
    conn: sqlite3.Connection,
    subscription_id: int,
    *,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Pause scheduling; the ledger and next due moment stay. Idempotent."""
    require_report_subscriptions_schema(conn)
    paused_at = moment(at, field="at")
    with transaction(conn):
        row = subscription_row(conn, subscription_id)
        if str(row["status"]) != "paused":
            if paused_at < parse_ts(str(row["created_at"])):
                raise ValidationError(
                    f"paused at {format_ts(paused_at)} is before the subscription "
                    f"was created at {row['created_at']}"
                )
            conn.execute(
                "UPDATE report_subscriptions SET status = 'paused', updated_at = ?, "
                "updated_by = ? WHERE id = ? AND status <> 'paused'",
                (format_ts(paused_at), actor_name(actor), subscription_id),
            )
            _audit(conn, actor, "paused", subscription_id, {"name": str(row["name"])})
            row = subscription_row(conn, subscription_id)
    return present_subscription(row)


def resume_subscription(
    conn: sqlite3.Connection,
    subscription_id: int,
    *,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Resume scheduling from the resume moment. Idempotent.

    The next due moment is recomputed strictly after ``at``, so
    periods that passed while paused are skipped rather than
    arriving as a backlog of stale reports -- but never into a
    period the run ledger already covers.
    """
    require_report_subscriptions_schema(conn)
    resumed_at = moment(at, field="at")
    with transaction(conn):
        row = subscription_row(conn, subscription_id)
        if str(row["status"]) != "active":
            # A resume stamped before the pause (or before creation)
            # would re-due the subscription in the past and stretch
            # the paused gap into the next run.
            if resumed_at < parse_ts(str(row["updated_at"])) or resumed_at < parse_ts(
                str(row["created_at"])
            ):
                raise ValidationError(
                    f"resumed at {format_ts(resumed_at)} is before the subscription "
                    f"was paused at {row['updated_at']}"
                )
            bound = resumed_at
            last_end = last_period_end(conn, subscription_id)
            if last_end is not None:
                if last_end >= date.max:
                    raise ValidationError("the next due moment runs past the calendar")
                covered_until = datetime.combine(
                    last_end + timedelta(days=1),
                    clean_send_time(str(row["send_time"])),
                    tzinfo=UTC,
                )
                bound = max(bound, covered_until)
            next_due = next_due_after(
                str(row["cadence"]),
                after=bound,
                send_time=str(row["send_time"]),
                weekday=None if row["weekday"] is None else int(row["weekday"]),
                day_of_month=None if row["day_of_month"] is None else int(row["day_of_month"]),
            )
            conn.execute(
                "UPDATE report_subscriptions SET status = 'active', next_due_at = ?, "
                "updated_at = ?, updated_by = ? WHERE id = ? AND status <> 'active'",
                (format_ts(next_due), format_ts(resumed_at), actor_name(actor), subscription_id),
            )
            _audit(
                conn,
                actor,
                "resumed",
                subscription_id,
                {"name": str(row["name"]), "next_due_at": format_ts(next_due)},
            )
            row = subscription_row(conn, subscription_id)
    return present_subscription(row)
