"""Run-ledger handlers for report subscription snapshot import.

Split out of ``interchange_import_report_subscriptions`` for size;
re-exported there so callers have one import. Runs are the
append-only ledger, keyed by subscription and covered period: an
existing run is terminal identical-only history, while new runs
may ledger against a pre-existing subscription. Subscriptions an
import creates or changes are re-judged against their ledger
afterwards: periods never overlap, run stamps increase with the
periods, ``last_run_at`` is the latest run, and the next due
moment sits past everything the ledger already covers.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import _date, _required_timestamp, _text
from frostline.report_subscriptions_common import clean_recipients
from frostline.report_subscriptions_schedule import FORMATS
from frostline.timeutil import parse_ts
from frostline.validation import optional_text, require_choice, require_text

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_RUN_FIELDS = (
    "subscription_id",
    "period_start",
    "period_end",
    "format",
    "recipients",
    "note",
    "ran_at",
    "ran_by",
)


def _touched(imp: _Importer) -> set[int]:
    """Subscription ids this import created or changed."""
    touched: set[int] = imp.__dict__.setdefault("_report_subscription_touched", set())
    return touched


def _subscription(imp: _Importer, name: str) -> Any:
    return imp.conn.execute(
        "SELECT * FROM report_subscriptions WHERE name = ? COLLATE NOCASE",
        (name,),
    ).fetchone()


def _named_subscription(imp: _Importer, row: dict[str, Any]) -> tuple[str, Any]:
    name = require_text(_text(row, "subscription_name"), field="subscription_name", max_length=120)
    subscription = _subscription(imp, name)
    if subscription is None:
        raise NotFoundError("report subscription", name)
    return name, subscription


def _clean_recipients(row: dict[str, Any]) -> str:
    raw = _text(row, "recipients")
    cleaned = clean_recipients(raw.split(","))
    if ",".join(cleaned) != raw:
        raise ValidationError(f"recipients must be deduplicated lowercase addresses, got {raw!r}")
    return raw


def _clean_by(row: dict[str, Any], field: str) -> str:
    return optional_text(_text(row, field), field=field, max_length=80)


def _schedule_day_ok(
    cadence: str, weekday: int | None, day_of_month: int | None, day: date
) -> bool:
    """Whether ``day`` is a date this cadence can fall due on."""
    if cadence == "weekly":
        return day.weekday() == weekday
    if cadence == "monthly":
        if day_of_month is None:  # judged by clean_schedule; fail closed
            raise ValidationError("monthly schedule needs a day of month")
        return day.day == min(day_of_month, calendar.monthrange(day.year, day.month)[1])
    return True


def import_report_subscription_runs(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        subscription_name, subscription = _named_subscription(imp, row)
        subscription_id = int(subscription["id"])
        period_start = _date(row, "period_start")
        period_end = _date(row, "period_end")
        label = f"report run {subscription_name} {period_start}..{period_end}"
        if period_end < period_start:
            raise ValidationError(f"{label} ends before it starts")
        format_ = require_choice(_text(row, "format", default="json"), FORMATS, field="format")
        recipients = _clean_recipients(row)
        note = optional_text(_text(row, "note"), field="note", max_length=500)
        ran_at = _required_timestamp(row, "ran_at")
        if parse_ts(ran_at).date() <= date.fromisoformat(period_end):
            raise ValidationError(f"{label} ran at {ran_at}, before its period had finished")
        due_date = date.fromisoformat(period_end) + timedelta(days=1)
        weekday = subscription["weekday"]
        day_of_month = subscription["day_of_month"]
        if not _schedule_day_ok(
            str(subscription["cadence"]),
            None if weekday is None else int(weekday),
            None if day_of_month is None else int(day_of_month),
            due_date,
        ):
            raise ValidationError(
                f"{label} ends the day before {due_date.isoformat()}, "
                f"which is not a {subscription['cadence']} due date"
            )
        values = (
            subscription_id,
            period_start,
            period_end,
            format_,
            recipients,
            note,
            ran_at,
            _clean_by(row, "ran_by"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM report_subscription_runs "
            "WHERE subscription_id = ? AND period_start = ? AND period_end = ?",
            (subscription_id, period_start, period_end),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in _RUN_FIELDS
        )

        def guard_terminal() -> None:
            if existing_row is not None and not identical:
                raise StateError(
                    f"{label} is ledgered history; snapshot import cannot rewrite a recorded run"
                )
            _touched(imp).add(subscription_id)

        imp.upsert(
            "report_subscription_runs",
            f"{subscription_name}|{period_start}|{period_end}",
            existing,
            insert_sql=(
                "INSERT INTO report_subscription_runs "
                "(subscription_id, period_start, period_end, format, "
                "recipients, note, ran_at, ran_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE report_subscription_runs SET format = ?, "
                "recipients = ?, note = ?, ran_at = ?, ran_by = ? "
                "WHERE id = ?"
            ),
            update_params=(*values[3:], existing),
            before_update=guard_terminal,
        )
        if existing is None:
            _touched(imp).add(subscription_id)

    imp._each("report_subscription_runs", rows, handle)


def validate_report_subscription_coherence(imp: _Importer) -> None:
    """Re-judge touched subscriptions against their run ledger."""
    for subscription_id in sorted(_touched(imp)):
        subscription = imp.conn.execute(
            "SELECT * FROM report_subscriptions WHERE id = ?", (subscription_id,)
        ).fetchone()
        if subscription is None:
            continue
        runs = imp.conn.execute(
            "SELECT * FROM report_subscription_runs WHERE subscription_id = ? "
            "ORDER BY period_start, period_end, ran_at, id",
            (subscription_id,),
        ).fetchall()
        problems: list[str] = []
        for previous, current in pairwise(runs):
            if str(current["period_start"]) <= str(previous["period_end"]):
                problems.append("run periods overlap")
            if str(current["ran_at"]) <= str(previous["ran_at"]):
                problems.append("run stamps do not increase with their periods")
        latest_run = max((str(run["ran_at"]) for run in runs), default="")
        if str(subscription["last_run_at"]) != latest_run:
            problems.append("last_run_at is not the latest ledgered run")
        if runs:
            last_end = max(str(run["period_end"]) for run in runs)
            if str(subscription["next_due_at"])[:10] <= last_end:
                problems.append("next_due_at sits inside a period the ledger covers")
        for problem in dict.fromkeys(problems):
            imp.errors.append(
                {
                    "entity": "report_subscriptions",
                    "key": str(subscription["name"]),
                    "error": f"report subscription {subscription['name']}: {problem}",
                }
            )
