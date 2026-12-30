"""Schema for the document register and retention.

The DDL is not wired into the numbered migrations yet; the builder
appends :data:`DOCUMENTS_DDL` to the ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.documents_schema import DOCUMENTS_DDL

    _DDL = (..., DOCUMENTS_DDL)

Until that lands, :func:`apply_documents_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_documents_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any database that already has
``sites`` and ``labour_workers``.

Model notes:

- A document is a controlled record -- a procedure, a policy, a
  form, a certificate -- with an owner, an optional site, and a
  workflow: ``draft`` -> ``in_review`` -> ``approved`` ->
  ``obsolete``. Adding a version to an approved document sends it
  back to ``draft`` for a fresh review cycle; the version ledger
  keeps every revision and what changed.
- Retention is policy per category: how many years an obsolete
  document of that category is kept before disposition (destroy,
  archive, or review again). The disposition due date is derived
  from the obsolete date and the current policy, never stored, so
  a policy change re-judges the whole register at once. A category
  with no policy has no due date and shows up in the disposition
  report as needing a policy, never as silently disposable.
- A legal hold freezes disposition regardless of dates. Placing
  and releasing a hold both need a reason, and both are audited.
- Acknowledgements track who must read the current approved
  version: a requirement row per worker per version, stamped when
  the worker confirms. A new version starts a fresh set of
  requirements; the old ones stay as history.

Timestamps are stored UTC ISO strings, empty string meaning "has
not happened yet"; effective, review, obsolete, and disposition
dates are calendar dates.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

DOCUMENTS_DDL = """
CREATE TABLE document_retention_policies (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL UNIQUE,
    retention_years INTEGER NOT NULL
        CHECK (retention_years BETWEEN 1 AND 100),
    disposition_action TEXT NOT NULL DEFAULT 'destroy'
        CHECK (disposition_action IN ('destroy', 'archive', 'review')),
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE documents (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    owner TEXT NOT NULL,
    site_id INTEGER REFERENCES sites(id),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'in_review', 'approved', 'obsolete')),
    current_version INTEGER NOT NULL DEFAULT 1 CHECK (current_version >= 1),
    review_interval_months INTEGER NOT NULL DEFAULT 12
        CHECK (review_interval_months BETWEEN 1 AND 120),
    effective_date TEXT NOT NULL DEFAULT '',
    review_due_date TEXT NOT NULL DEFAULT '',
    approved_at TEXT NOT NULL DEFAULT '',
    approved_by TEXT NOT NULL DEFAULT '',
    obsolete_date TEXT NOT NULL DEFAULT '',
    obsolete_reason TEXT NOT NULL DEFAULT '',
    legal_hold INTEGER NOT NULL DEFAULT 0 CHECK (legal_hold IN (0, 1)),
    legal_hold_reason TEXT NOT NULL DEFAULT '',
    legal_hold_at TEXT NOT NULL DEFAULT '',
    disposed_date TEXT NOT NULL DEFAULT '',
    disposition_method TEXT NOT NULL DEFAULT ''
        CHECK (disposition_method IN ('', 'destroy', 'archive')),
    disposed_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (status <> 'approved' OR approved_at <> ''),
    CHECK (status <> 'approved' OR effective_date <> ''),
    CHECK (status <> 'obsolete' OR obsolete_date <> ''),
    CHECK (legal_hold = 0 OR legal_hold_reason <> ''),
    CHECK (disposed_date = '' OR status = 'obsolete'),
    CHECK (disposed_date = '' OR disposition_method <> '')
);
CREATE INDEX idx_documents_status_category
    ON documents(status, category);
CREATE INDEX idx_documents_site_status
    ON documents(site_id, status);
CREATE INDEX idx_documents_review_due
    ON documents(review_due_date) WHERE status = 'approved';

CREATE TABLE document_versions (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    version_no INTEGER NOT NULL CHECK (version_no >= 1),
    change_summary TEXT NOT NULL,
    author TEXT NOT NULL,
    created_at TEXT NOT NULL,
    superseded_at TEXT NOT NULL DEFAULT '',
    UNIQUE (document_id, version_no)
);
CREATE INDEX idx_document_versions_document
    ON document_versions(document_id, version_no);

CREATE TABLE document_acknowledgements (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    version_no INTEGER NOT NULL CHECK (version_no >= 1),
    worker_id INTEGER NOT NULL REFERENCES labour_workers(id),
    required_at TEXT NOT NULL,
    acknowledged_at TEXT NOT NULL DEFAULT '',
    UNIQUE (document_id, version_no, worker_id)
);
CREATE INDEX idx_document_acks_worker
    ON document_acknowledgements(worker_id, acknowledged_at);
CREATE INDEX idx_document_acks_document
    ON document_acknowledgements(document_id, version_no, acknowledged_at);
"""

DOCUMENTS_TABLES: tuple[str, ...] = (
    "document_retention_policies",
    "documents",
    "document_versions",
    "document_acknowledgements",
)


apply_documents_schema, documents_present, require_documents_schema = schema_functions(
    name="documents",
    label="documents",
    table_label="document",
    tables=DOCUMENTS_TABLES,
    ddl=DOCUMENTS_DDL,
    missing=(
        "document tables are missing from this database; "
        "upgrade Frostline so the documents migration runs"
    ),
    plural=True,
)
