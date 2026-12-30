"""Shared row handling for report subscriptions.

The pieces both the subscription register
(``report_subscriptions``) and the run ledger
(``report_subscriptions_runs``) need: loading a row by id with
typed failures, presenting it, judging an operator moment, and
cleaning the recipient list. Kept here so neither module imports
the other.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.db import fetch_one
from frostline.errors import NotFoundError, ValidationError
from frostline.report_subscriptions_schedule import MAX_RECIPIENTS
from frostline.timeutil import clean_ts, parse_ts, utcnow
from frostline.validation import MAX_STORABLE_INT, require_email

# The longest address SMTP accepts as a path; anything longer is a
# paste error, not a recipient.
MAX_RECIPIENT_LENGTH = 254


def subscription_row(conn: sqlite3.Connection, subscription_id: int) -> sqlite3.Row:
    if (
        isinstance(subscription_id, bool)
        or not isinstance(subscription_id, int)
        or not -MAX_STORABLE_INT <= subscription_id <= MAX_STORABLE_INT
    ):
        raise ValidationError(f"subscription id must be a whole number, got {subscription_id!r}")
    row = fetch_one(conn, "SELECT * FROM report_subscriptions WHERE id = ?", (subscription_id,))
    if row is None:
        raise NotFoundError("report subscription", subscription_id)
    return row


def present_subscription(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "name": str(row["name"]),
        "report_kind": str(row["report_kind"]),
        "cadence": str(row["cadence"]),
        "weekday": None if row["weekday"] is None else int(row["weekday"]),
        "day_of_month": None if row["day_of_month"] is None else int(row["day_of_month"]),
        "send_time": str(row["send_time"]),
        "format": str(row["format"]),
        "recipients": str(row["recipients"]).split(","),
        "status": str(row["status"]),
        "next_due_at": str(row["next_due_at"]),
        "last_run_at": str(row["last_run_at"]),
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
        "updated_at": str(row["updated_at"]),
        "updated_by": str(row["updated_by"]),
    }


def moment(value: str | None, *, field: str) -> datetime:
    """An operator moment: ``None`` means now, anything else is judged.

    A falsy or non-string value is never silently "now": that
    would stamp a record with a moment the operator never named.
    """
    if value is None:
        return utcnow()
    return parse_ts(clean_ts(value, field=field), field=field)


def clean_recipients(recipients: object) -> list[str]:
    """A non-empty, bounded, de-duplicated list of email addresses."""
    if isinstance(recipients, str) or not isinstance(recipients, (tuple, list)):
        raise ValidationError(f"recipients must be a list of email addresses, got {recipients!r}")
    cleaned: list[str] = []
    for entry in recipients:
        address = require_email(entry, field="recipient")
        # Recipients are stored comma-joined on the row, so a comma
        # inside one address would split into recipients nobody
        # named; control characters have no place in an address
        # either, however email-shaped the rest looks.
        if (
            len(address) > MAX_RECIPIENT_LENGTH
            or "," in address
            or any(ord(char) < 33 or 127 <= ord(char) < 160 for char in address)
        ):
            raise ValidationError(f"recipient must be an email address, got {entry!r}")
        if address not in cleaned:
            cleaned.append(address)
    if not cleaned:
        raise ValidationError("a subscription needs at least one recipient")
    if len(cleaned) > MAX_RECIPIENTS:
        raise ValidationError(f"a subscription takes at most {MAX_RECIPIENTS} recipients")
    return cleaned
