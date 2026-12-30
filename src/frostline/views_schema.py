"""Schema for saved searches/views.

:data:`VIEWS_DDL` is migration 54 in the append-only ``_DDL``
tuple in ``db_migrations.py``. :func:`apply_views_schema` also
creates the table directly (that is how some tests build their
databases), and service entry points call
:func:`require_views_schema` so an older database fails with a
typed error instead of a raw sqlite message.

Only one new table and its indexes are created; nothing existing is
altered. A saved view is a named filter over one entity list ("lots
expiring this week", "my open claims"), kept per owner so two
operators can each keep a view with the same name over the same
entity. A view may be shared, which makes it visible to everyone
without giving away ownership, and each owner may mark one view per
entity as their default. The partial unique index below is the
database-level backstop for that one-default rule; the service also
clears the previous default inside the same transaction.

The filter itself is stored as canonical JSON text (an object of
scalar or scalar-list values, validated by the service before it is
written); this module never interprets it.

Timestamps are stored UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

VIEWS_DDL = """
CREATE TABLE saved_views (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    entity TEXT NOT NULL,
    filter_json TEXT NOT NULL DEFAULT '{}',
    owner TEXT NOT NULL,
    shared INTEGER NOT NULL DEFAULT 0 CHECK (shared IN (0, 1)),
    is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (name <> ''),
    CHECK (entity <> ''),
    CHECK (owner <> '')
);
CREATE UNIQUE INDEX idx_saved_views_owner_entity_name
    ON saved_views(owner COLLATE NOCASE, entity, name COLLATE NOCASE);
CREATE UNIQUE INDEX idx_saved_views_one_default
    ON saved_views(owner COLLATE NOCASE, entity) WHERE is_default = 1;
CREATE INDEX idx_saved_views_entity ON saved_views(entity, shared, name);
"""

VIEWS_TABLES: tuple[str, ...] = ("saved_views",)


apply_views_schema, views_present, require_views_schema = schema_functions(
    name="views",
    label="views",
    table_label="saved views",
    tables=VIEWS_TABLES,
    ddl=VIEWS_DDL,
    missing=(
        "saved view tables are missing from this database; "
        "upgrade Frostline so the views migration runs"
    ),
)
