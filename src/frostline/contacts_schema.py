"""Schema for the address book.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`CONTACTS_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.contacts_schema import CONTACTS_DDL

    _DDL = (..., CONTACTS_DDL)

Until that lands, :func:`apply_contacts_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_contacts_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and their indexes are created; nothing existing is
altered, and no table here references the customer or supplier
registers: a contact is a person (or a switchboard) operators ring
or write to, named the way they say it, not a billing account.

Model notes:

- A contact is identified by name within its kind
  (``customer``/``supplier``/``carrier``/``other``), case-insensitively,
  so "Sam Reed" the carrier driver and "Sam Reed" at a customer can
  both exist while the same person is never entered twice under one
  kind. Archiving retires a contact without freeing the name; a
  returning contact is reactivated, keeping one history.
- Reachable channels live in ``contact_methods`` -- one row per
  email address or phone number, in the order given, the first of
  each type being the primary one lists show. The same switchboard
  number or shared inbox may appear on several contacts; channels
  are deliberately not unique across contacts.
- Tags live in ``contact_tags`` as canonical lowercase labels
  (``night-shift``, ``reefer``) so a search can pull every contact
  carrying one without scanning free-text notes.

Timestamps are stored UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

CONTACTS_DDL = """
CREATE TABLE contacts (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL
        CHECK (kind IN ('customer', 'supplier', 'carrier', 'other')),
    organisation TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived')),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (name <> '')
);
CREATE UNIQUE INDEX idx_contacts_name_kind
    ON contacts(name COLLATE NOCASE, kind);
CREATE TABLE contact_methods (
    id INTEGER PRIMARY KEY,
    contact_id INTEGER NOT NULL REFERENCES contacts(id),
    method_type TEXT NOT NULL CHECK (method_type IN ('email', 'phone')),
    value TEXT NOT NULL,
    position INTEGER NOT NULL CHECK (position >= 0),
    UNIQUE (contact_id, method_type, value),
    CHECK (value <> '')
);
CREATE INDEX idx_contact_methods_contact
    ON contact_methods(contact_id, method_type, position);
CREATE INDEX idx_contact_methods_value
    ON contact_methods(method_type, value);
CREATE TABLE contact_tags (
    contact_id INTEGER NOT NULL REFERENCES contacts(id),
    tag TEXT NOT NULL,
    PRIMARY KEY (contact_id, tag),
    CHECK (tag <> '')
);
CREATE INDEX idx_contact_tags_tag ON contact_tags(tag, contact_id);
"""

CONTACTS_TABLES: tuple[str, ...] = ("contacts", "contact_methods", "contact_tags")


apply_contacts_schema, contacts_present, require_contacts_schema = schema_functions(
    name="contacts",
    label="contacts",
    table_label="address book",
    tables=CONTACTS_TABLES,
    ddl=CONTACTS_DDL,
    missing=(
        "contact tables are missing from this database; "
        "upgrade Frostline so the contacts migration runs"
    ),
    plural=True,
)
