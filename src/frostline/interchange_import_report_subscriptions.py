"""Report subscription handlers for snapshot import (version 17).

Subscriptions are keyed by their unique name and carry their whole
schedule on the row, so a restored subscription is due exactly when
the original was; pausing and resuming stay operator actions, never
import side effects. Runs are the append-only ledger, keyed by
subscription and covered period: an existing run is terminal
identical-only history, while new runs may ledger against a
pre-existing subscription, exactly as budget actuals post against
an existing budget. Subscriptions this import creates or changes
are re-judged against their ledger afterwards: periods never
overlap, run stamps increase with the periods, ``last_run_at`` is
the latest run, and the next due moment sits past everything the
ledger already covers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _opt_int,
    _opt_timestamp,
    _required_timestamp,
    _text,
)
from frostline.report_subscriptions_schedule import (
    CADENCES,
    FORMATS,
    REPORT_KINDS,
    SUBSCRIPTION_STATUSES,
    clean_schedule,
    clean_send_time,
)
from frostline.timeutil import parse_ts
from frostline.validation import require_choice, require_text

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_report_subscriptions(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        raw_name = _text(row, "name")
        name = require_text(raw_name, field="name", max_length=120)
        if raw_name != name:
            raise ValidationError(f"report subscription name {raw_name!r} is not canonical")
        report_kind = require_choice(_text(row, "report_kind"), REPORT_KINDS, field="report_kind")
        cadence = require_choice(_text(row, "cadence"), CADENCES, field="cadence")
        weekday, day_of_month = clean_schedule(
            cadence, _opt_int(row, "weekday"), _opt_int(row, "day_of_month")
        )
        raw_send_time = _text(row, "send_time")
        send_time = clean_send_time(raw_send_time).strftime("%H:%M")
        if raw_send_time != send_time:
            raise ValidationError(f"send_time {raw_send_time!r} is not canonical")
        format_ = require_choice(_text(row, "format", default="json"), FORMATS, field="format")
        recipients = _clean_recipients(row)
        status = require_choice(
            _text(row, "status", default="active"), SUBSCRIPTION_STATUSES, field="status"
        )
        next_due_at = _required_timestamp(row, "next_due_at")
        last_run_at = _opt_timestamp(row, "last_run_at")
        created_at = _required_timestamp(row, "created_at")
        updated_at = _required_timestamp(row, "updated_at")
        label = f"report subscription {name}"
        if updated_at < created_at:
            raise ValidationError(
                f"{label} was updated at {updated_at} before it was created at {created_at}"
            )
        if next_due_at <= created_at:
            raise ValidationError(f"{label} is due at {next_due_at}, before its creation")
        due_moment = parse_ts(next_due_at)
        if due_moment.strftime("%H:%M:%S") != f"{send_time}:00" or not _schedule_day_ok(
            cadence, weekday, day_of_month, due_moment.date()
        ):
            raise ValidationError(
                f"{label} next_due_at {next_due_at} is not a {cadence} moment at {send_time} UTC"
            )
        if last_run_at and not created_at <= last_run_at <= updated_at:
            raise ValidationError(f"{label} last_run_at {last_run_at} sits outside its lifetime")
        values = (
            name,
            report_kind,
            cadence,
            weekday,
            day_of_month,
            send_time,
            format_,
            recipients,
            status,
            next_due_at,
            last_run_at,
            created_at,
            _clean_by(row, "created_by"),
            updated_at,
            _clean_by(row, "updated_by"),
        )
        existing_row = _subscription(imp, name)
        existing = int(existing_row["id"]) if existing_row is not None else None

        def mark_touched() -> None:
            if existing is not None:
                _touched(imp).add(existing)

        imp.upsert(
            "report_subscriptions",
            name,
            existing,
            insert_sql=(
                "INSERT INTO report_subscriptions (name, report_kind, "
                "cadence, weekday, day_of_month, send_time, format, "
                "recipients, status, next_due_at, last_run_at, "
                "created_at, created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE report_subscriptions SET name = ?, "
                "report_kind = ?, cadence = ?, weekday = ?, "
                "day_of_month = ?, send_time = ?, format = ?, "
                "recipients = ?, status = ?, next_due_at = ?, "
                "last_run_at = ?, created_at = ?, created_by = ?, "
                "updated_at = ?, updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
            before_update=mark_touched,
        )
        if existing is None:
            created = _subscription(imp, name)
            _touched(imp).add(int(created["id"]))

    imp._each("report_subscriptions", rows, handle)


# Run-ledger handlers and coherence live in
# ``report_subscriptions_import_runs`` (split for size);
# re-exported here so callers have one import.
from frostline.report_subscriptions_import_runs import (  # noqa: E402,F401
    _RUN_FIELDS,
    _clean_by,
    _clean_recipients,
    _named_subscription,
    _schedule_day_ok,
    _subscription,
    _touched,
    import_report_subscription_runs,
)
from frostline.report_subscriptions_import_runs import (  # noqa: E402
    validate_report_subscription_coherence as validate_report_subscription_coherence,  # noqa: PLC0414
)
