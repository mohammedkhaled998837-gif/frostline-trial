"""Schema for data-retention policies over operational logs.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`RETENTION_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.retention_schema import RETENTION_DDL

    _DDL = (..., RETENTION_DDL)

Until that lands, :func:`apply_retention_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_retention_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any database that already has
``audit_log``. The tables a policy can point at are a fixed
allowlist enforced by the ``target`` CHECK, not operator input:

- ``portal_access_log`` -- portal token verification attempts.
- ``webhook_delivery_attempts`` -- webhook delivery attempt log.
- ``readings`` -- sensor temperature readings. This target is
  archive-counts only: readings are cold-chain evidence behind
  excursion verdicts, so a policy reports how many rows an archive
  would cover and a sweep never deletes them.

The audit log and every financial table are deliberately absent
from the allowlist: retention here can never reach them, whatever
an operator configures.

Model notes:

- One policy per target: keep ``retain_days`` of rows, ``active``
  or ``paused``. Pausing is a status flip, never a delete, so the
  sweep ledger keeps pointing at a real policy.
- ``retention_sweeps`` is the append-only ledger of completed
  sweeps: which target, the cutoff judged, how many rows went in
  how many batches, who ran it, and when. Dry runs are not
  ledgered; they change nothing.
- Timestamps are stored UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

RETENTION_DDL = """
CREATE TABLE retention_policies (
    target TEXT PRIMARY KEY
        CHECK (target IN (
            'portal_access_log', 'webhook_delivery_attempts', 'readings'
        )),
    retain_days INTEGER NOT NULL CHECK (retain_days BETWEEN 1 AND 36500),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT ''
);

CREATE TABLE retention_sweeps (
    id INTEGER PRIMARY KEY,
    target TEXT NOT NULL
        CHECK (target IN (
            'portal_access_log', 'webhook_delivery_attempts', 'readings'
        )),
    cutoff_at TEXT NOT NULL,
    retain_days INTEGER NOT NULL CHECK (retain_days BETWEEN 1 AND 36500),
    rows_deleted INTEGER NOT NULL CHECK (rows_deleted >= 0),
    batches INTEGER NOT NULL CHECK (batches >= 0),
    note TEXT NOT NULL DEFAULT '',
    swept_at TEXT NOT NULL,
    swept_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_retention_sweeps_target
    ON retention_sweeps(target, swept_at);
"""

RETENTION_TABLES: tuple[str, ...] = (
    "retention_policies",
    "retention_sweeps",
)


apply_retention_schema, retention_present, require_retention_schema = schema_functions(
    name="retention",
    label="retention",
    table_label="retention",
    tables=RETENTION_TABLES,
    ddl=RETENTION_DDL,
    missing=(
        "retention tables are missing from this database; "
        "upgrade Frostline so the retention migration runs"
    ),
    plural=True,
)
