"""Schema for notification message templates.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`TEMPLATES_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.templates_schema import TEMPLATES_DDL

    _DDL = (..., TEMPLATES_DDL)

Until that lands, :func:`apply_templates_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_templates_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and their indexes are created; nothing existing is
altered.

Model notes:

- A template is identified by ``(key, channel)``: the same message
  (``excursion-alert``) usually exists once per channel it is sent
  on, with wording fitted to that channel. Channels are ``email``,
  ``sms``, and ``webhook``.
- Content is versioned. The register row carries the identity,
  status, and ``current_version`` pointer; every wording ever saved
  is an immutable row in ``message_template_versions``. Revising
  appends a version and moves the pointer; rolling back moves the
  pointer to an older version without rewriting history, so "what
  did the alert say last Tuesday" stays answerable.
- Each version stores its placeholder names (a JSON list) next to
  the subject and body they were parsed from, so rendering can
  judge missing and extra variables without re-parsing, and a
  reviewer can see a version's contract at a glance.
- An archived template keeps its versions but refuses to render:
  archiving is how a message is retired without losing the record
  of what it said.

Timestamps are stored UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

TEMPLATES_DDL = """
CREATE TABLE message_templates (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('email', 'sms', 'webhook')),
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived')),
    current_version INTEGER NOT NULL DEFAULT 1 CHECK (current_version >= 1),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (key <> '')
);
CREATE UNIQUE INDEX idx_message_templates_key_channel
    ON message_templates(key COLLATE NOCASE, channel);
CREATE TABLE message_template_versions (
    id INTEGER PRIMARY KEY,
    template_id INTEGER NOT NULL REFERENCES message_templates(id),
    version INTEGER NOT NULL CHECK (version >= 1),
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    placeholders TEXT NOT NULL DEFAULT '[]',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    UNIQUE (template_id, version),
    CHECK (body <> '')
);
CREATE INDEX idx_message_template_versions_template
    ON message_template_versions(template_id, version);
"""

TEMPLATES_TABLES: tuple[str, ...] = (
    "message_templates",
    "message_template_versions",
)


apply_templates_schema, templates_present, require_templates_schema = schema_functions(
    name="templates",
    label="message templates",
    table_label="message template",
    tables=TEMPLATES_TABLES,
    ddl=TEMPLATES_DDL,
    missing=(
        "message template tables are missing from this database; "
        "upgrade Frostline so the message templates migration runs"
    ),
    plural=True,
)
