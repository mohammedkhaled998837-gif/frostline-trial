"""Schema for feature flags.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`FLAGS_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.flags_schema import FLAGS_DDL

    _DDL = (..., FLAGS_DDL)

Until that lands, :func:`apply_flags_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_flags_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only new tables and their indexes are created; nothing existing is
altered. The override table references ``sites`` and ``customers``
by code text rather than by foreign key: an override names the
subject the way operators type it, and the service checks the code
exists when the override is set, inside the same transaction.

Model notes:

- A flag is a named switch (``new-picking-flow``) with a master
  ``enabled`` state and a ``rollout_percent``. When the master
  switch is on, a subject is in the rollout when its deterministic
  hash bucket falls below the percent, so raising the percent only
  ever adds subjects and lowering it only ever removes them.
- An override forces one site or one customer on or off regardless
  of the master switch and the rollout -- the escape hatch for
  piloting with one customer or holding one site back.
- Every change (creation, update, override set or removed) appends
  a row to ``feature_flag_history`` and an audit entry, so "who
  turned this on, and when" is answerable from the database alone.
  History rows are never updated or deleted by the service.

Timestamps are stored UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

FLAGS_DDL = """
CREATE TABLE feature_flags (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    rollout_percent INTEGER NOT NULL DEFAULT 0
        CHECK (rollout_percent BETWEEN 0 AND 100),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (key <> '')
);
CREATE UNIQUE INDEX idx_feature_flags_key
    ON feature_flags(key COLLATE NOCASE);
CREATE TABLE feature_flag_overrides (
    id INTEGER PRIMARY KEY,
    flag_id INTEGER NOT NULL REFERENCES feature_flags(id),
    subject_type TEXT NOT NULL CHECK (subject_type IN ('site', 'customer')),
    subject_code TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    UNIQUE (flag_id, subject_type, subject_code),
    CHECK (subject_code <> '')
);
CREATE INDEX idx_feature_flag_overrides_flag
    ON feature_flag_overrides(flag_id, subject_type);
CREATE TABLE feature_flag_history (
    id INTEGER PRIMARY KEY,
    flag_id INTEGER NOT NULL REFERENCES feature_flags(id),
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}',
    actor TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (action <> '')
);
CREATE INDEX idx_feature_flag_history_flag
    ON feature_flag_history(flag_id, id);
"""

FLAGS_TABLES: tuple[str, ...] = (
    "feature_flags",
    "feature_flag_overrides",
    "feature_flag_history",
)


apply_flags_schema, flags_present, require_flags_schema = schema_functions(
    name="flags",
    label="feature flags",
    table_label="feature flag",
    tables=FLAGS_TABLES,
    ddl=FLAGS_DDL,
    missing=(
        "feature flag tables are missing from this database; "
        "upgrade Frostline so the feature flags migration runs"
    ),
    plural=True,
)
