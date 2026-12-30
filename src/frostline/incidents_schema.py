"""Schema for incident management and CAPA (corrective/preventive action).

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`INCIDENTS_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.incidents_schema import INCIDENTS_DDL

    MIGRATION_N = INCIDENTS_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_incidents_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_incidents_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is altered,
so the script is safe on any database that already has ``sites`` and
``chambers``.

Model notes:

- An incident is the quality/safety record of something that went
  wrong (or nearly did): category, severity, where it happened
  (optional site and chamber links), when it occurred and when it
  was reported, containment, and root cause. Excursion, claim, and
  work-order references are stored as plain text: they point at
  records owned by other domains (or by paper systems), and the
  incident must stay readable even if those records are archived.
- The timeline is append-only. Operator notes sit next to the
  automatic entries the lifecycle writes (investigation started,
  root cause recorded, effectiveness checked, closed), so the story
  of an incident reads in one place in time order.
- CAPA actions are the corrective and preventive commitments that
  come out of an incident, each with an owner and a due date. An
  incident cannot close while an action is still open, and closure
  additionally requires a passed effectiveness check: finishing the
  actions is not the same as proving they worked.

Timestamps are stored UTC ISO strings, empty string meaning "has not
happened yet"; due dates are plain ``YYYY-MM-DD`` dates.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

INCIDENTS_DDL = """
CREATE TABLE incidents (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL
        CHECK (category IN ('temperature', 'equipment', 'safety',
                            'quality', 'security')),
    severity TEXT NOT NULL DEFAULT 'medium'
        CHECK (severity IN ('low', 'medium', 'high', 'critical')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'investigating',
                          'awaiting_verification', 'closed', 'cancelled')),
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    site_id INTEGER REFERENCES sites(id),
    chamber_id INTEGER REFERENCES chambers(id),
    reported_by TEXT NOT NULL DEFAULT '',
    occurred_at TEXT NOT NULL,
    reported_at TEXT NOT NULL,
    containment TEXT NOT NULL DEFAULT '',
    root_cause TEXT NOT NULL DEFAULT '',
    excursion_ref TEXT NOT NULL DEFAULT '',
    claim_ref TEXT NOT NULL DEFAULT '',
    work_order_ref TEXT NOT NULL DEFAULT '',
    effectiveness_result TEXT NOT NULL DEFAULT ''
        CHECK (effectiveness_result IN ('', 'pass', 'fail')),
    effectiveness_note TEXT NOT NULL DEFAULT '',
    effectiveness_checked_by TEXT NOT NULL DEFAULT '',
    effectiveness_checked_at TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL DEFAULT '',
    closure_note TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (status <> 'closed' OR closed_at <> ''),
    CHECK (status <> 'closed' OR effectiveness_result = 'pass'),
    CHECK (status <> 'cancelled' OR cancel_reason <> ''),
    CHECK (effectiveness_result = '' OR effectiveness_checked_at <> '')
);
CREATE INDEX idx_incidents_status_severity
    ON incidents(status, severity);
CREATE INDEX idx_incidents_category_occurred
    ON incidents(category, occurred_at);
CREATE INDEX idx_incidents_site ON incidents(site_id);
CREATE INDEX idx_incidents_chamber ON incidents(chamber_id);

CREATE TABLE incident_timeline (
    id INTEGER PRIMARY KEY,
    incident_id INTEGER NOT NULL REFERENCES incidents(id),
    kind TEXT NOT NULL DEFAULT 'note'
        CHECK (kind IN ('note', 'status', 'containment', 'root_cause',
                        'action', 'effectiveness', 'link')),
    body TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    entry_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_incident_timeline_incident
    ON incident_timeline(incident_id, entry_at, id);

CREATE TABLE incident_actions (
    id INTEGER PRIMARY KEY,
    incident_id INTEGER NOT NULL REFERENCES incidents(id),
    kind TEXT NOT NULL
        CHECK (kind IN ('corrective', 'preventive')),
    description TEXT NOT NULL,
    owner TEXT NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'in_progress', 'completed', 'cancelled')),
    completed_at TEXT NOT NULL DEFAULT '',
    completion_note TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (status <> 'completed' OR completed_at <> ''),
    CHECK (status <> 'cancelled' OR cancel_reason <> '')
);
CREATE INDEX idx_incident_actions_incident
    ON incident_actions(incident_id, status);
CREATE INDEX idx_incident_actions_due
    ON incident_actions(status, due_date);
"""

INCIDENTS_TABLES: tuple[str, ...] = (
    "incidents",
    "incident_timeline",
    "incident_actions",
)


apply_incidents_schema, incidents_present, require_incidents_schema = schema_functions(
    name="incidents",
    label="incident",
    table_label="incident",
    tables=INCIDENTS_TABLES,
    ddl=INCIDENTS_DDL,
    missing=(
        "incident tables are missing from this database; "
        "upgrade Frostline so the incident migration runs"
    ),
    plural=True,
)
