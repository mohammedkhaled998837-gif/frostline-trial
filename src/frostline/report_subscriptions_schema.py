"""Schema for scheduled report subscriptions and their run ledger.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`REPORT_SUBSCRIPTIONS_DDL` to the append-only ``_DDL``
tuple in ``db_migrations.py`` (position in the tuple is the
version)::

    from frostline.report_subscriptions_schema import REPORT_SUBSCRIPTIONS_DDL

    _DDL = (..., REPORT_SUBSCRIPTIONS_DDL)

Until that lands, :func:`apply_report_subscriptions_schema` creates
the tables directly (that is how the tests build their databases),
and service entry points call
:func:`require_report_subscriptions_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any database that already has
``audit_log``.

Model notes:

- A subscription says "send report X to these people on this
  cadence". ``report_kind`` names a leaf of the ``report`` command
  group (``dashboard``, ``occupancy``, ``compliance``,
  ``throughput``, ``statement``, ``valuation``); the subscription
  records the intent and the schedule, while producing and sending
  the report stays with the operator's tooling, which polls the
  due list and marks each run here.
- ``cadence`` is ``daily``, ``weekly``, or ``monthly``. Weekly
  subscriptions carry ``weekday`` (0 = Monday .. 6 = Sunday),
  monthly ones ``day_of_month`` (1-31, clamped to the month's last
  day, so 31 means month-end in February), daily ones neither.
  ``send_time`` is a UTC ``HH:MM`` wall time; Frostline schedules
  in UTC like everything else it stores.
- ``recipients`` is a comma-joined set of email addresses on the
  row, like portal token scopes: small, operator-managed, and read
  whole every time.
- ``next_due_at`` is the next scheduled moment, maintained by the
  service whenever a subscription is created, resumed, or marked
  run. Pausing is a status flip, never a delete: the run ledger
  keeps pointing at a real subscription, and resuming recomputes
  the next due moment from the resume time (periods missed while
  paused are skipped, not caught up).
- ``report_subscription_runs`` is the append-only ledger: one row
  per marked run, carrying the period the run covered
  (``period_start`` .. ``period_end``, inclusive dates) plus a
  snapshot of the format and recipients actually used, so "who was
  sent the March valuation, and what did it cover" stays
  answerable after the subscription itself changes. A run marked
  late covers everything since the previous run's period ended,
  so periods tile without gaps or overlaps.

Timestamps are stored UTC ISO strings, empty string meaning "has
not happened yet"; period bounds are plain ``YYYY-MM-DD`` dates.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

REPORT_SUBSCRIPTIONS_DDL = """
CREATE TABLE report_subscriptions (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    report_kind TEXT NOT NULL
        CHECK (report_kind IN (
            'dashboard', 'occupancy', 'compliance',
            'throughput', 'statement', 'valuation'
        )),
    cadence TEXT NOT NULL
        CHECK (cadence IN ('daily', 'weekly', 'monthly')),
    weekday INTEGER CHECK (weekday IS NULL OR weekday BETWEEN 0 AND 6),
    day_of_month INTEGER
        CHECK (day_of_month IS NULL OR day_of_month BETWEEN 1 AND 31),
    send_time TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT 'json'
        CHECK (format IN ('json', 'csv')),
    recipients TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused')),
    next_due_at TEXT NOT NULL,
    last_run_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (recipients <> ''),
    CHECK (length(send_time) = 5),
    CHECK (
        (cadence = 'daily' AND weekday IS NULL AND day_of_month IS NULL)
        OR (cadence = 'weekly' AND weekday IS NOT NULL AND day_of_month IS NULL)
        OR (cadence = 'monthly' AND weekday IS NULL AND day_of_month IS NOT NULL)
    )
);
CREATE INDEX idx_report_subscriptions_due
    ON report_subscriptions(status, next_due_at);
CREATE INDEX idx_report_subscriptions_kind
    ON report_subscriptions(report_kind, cadence);

CREATE TABLE report_subscription_runs (
    id INTEGER PRIMARY KEY,
    subscription_id INTEGER NOT NULL REFERENCES report_subscriptions(id),
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    format TEXT NOT NULL CHECK (format IN ('json', 'csv')),
    recipients TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    ran_at TEXT NOT NULL,
    ran_by TEXT NOT NULL DEFAULT '',
    UNIQUE (subscription_id, period_start, period_end),
    CHECK (period_end >= period_start),
    CHECK (recipients <> '')
);
CREATE INDEX idx_report_subscription_runs_sub
    ON report_subscription_runs(subscription_id, period_end);
"""

REPORT_SUBSCRIPTIONS_TABLES: tuple[str, ...] = (
    "report_subscriptions",
    "report_subscription_runs",
)


(
    apply_report_subscriptions_schema,
    report_subscriptions_present,
    require_report_subscriptions_schema,
) = schema_functions(
    name="report_subscriptions",
    label="report subscriptions",
    table_label="report subscription",
    tables=REPORT_SUBSCRIPTIONS_TABLES,
    ddl=REPORT_SUBSCRIPTIONS_DDL,
    missing=(
        "report subscription tables are missing from this database; "
        "upgrade Frostline so the report subscriptions migration runs"
    ),
    plural=True,
)
