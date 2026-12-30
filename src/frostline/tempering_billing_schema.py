"""Schema for billing completed tempering jobs.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`TEMPERING_BILLING_DDL` as the next migration in
``db_migrations.py`` (after the returns migration, so 12 at the time
of writing) and bumps ``SCHEMA_VERSION``::

    from frostline.tempering_billing_schema import TEMPERING_BILLING_DDL

    MIGRATION_N = TEMPERING_BILLING_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_tempering_billing_schema` creates the
table directly (that is how the tests build their databases), and
service entry points that must have it call
:func:`require_tempering_billing_schema` so an older database fails
with a typed error instead of a raw sqlite message.

One linking table, ``tempering_job_billing``, records which invoice
charged which completed job. ``tempering_jobs`` itself is never
altered. A job may appear several times over its life -- billed,
released when that invoice was voided, billed again -- but the
partial unique index guarantees at most one *active* (unreleased)
link per job, which is the database-level statement of "chargeable
once only". Released rows stay as history; the audit trail carries
the same story in operator terms.

The script also rebuilds ``invoice_lines`` with ``'tempering'``
added to its ``kind`` CHECK, following SQLite's table-rebuild
procedure (foreign keys off, copy, drop, rename, re-index). The
rebuild preserves every row and id, so ``credit_note_lines``
references keep pointing at the same lines, and re-running the
script is harmless if a migration is ever retried.

The charge is copied onto the link at claim time. The job's own
``charge_cents`` never changes after completion, so the copy is a
snapshot for reconciliation, not a second source of truth: if the
two ever disagree, something edited the database by hand and the
claim path refuses to proceed.
"""

from __future__ import annotations

from frostline.billing_schema_common import CHARGE_LINK_TAIL_DDL, invoice_lines_rebuild_ddl
from frostline.schema_common import schema_functions

TEMPERING_BILLING_DDL = (
    invoice_lines_rebuild_ddl(("tempering",))
    + """CREATE TABLE IF NOT EXISTS tempering_job_billing (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES tempering_jobs(id),
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
"""
    + CHARGE_LINK_TAIL_DDL
    + """CREATE UNIQUE INDEX IF NOT EXISTS idx_tempering_billing_active_job
    ON tempering_job_billing(job_id) WHERE released_at = '';
CREATE INDEX IF NOT EXISTS idx_tempering_billing_invoice
    ON tempering_job_billing(invoice_id);
COMMIT;
PRAGMA foreign_keys = ON;
"""
)

TEMPERING_BILLING_TABLES: tuple[str, ...] = ("tempering_job_billing",)


apply_tempering_billing_schema, tempering_billing_present, require_tempering_billing_schema = (
    schema_functions(
        name="tempering_billing",
        tables=TEMPERING_BILLING_TABLES,
        ddl=TEMPERING_BILLING_DDL,
        missing=(
            "tempering billing tables are missing from this database; "
            "upgrade Frostline so the tempering billing migration runs"
        ),
        present_tables=("tempering_jobs", *TEMPERING_BILLING_TABLES),
        prerequisites=("tempering_jobs", "invoices"),
        prerequisite_missing=(
            "tempering billing schema needs tempering_jobs and invoices; "
            "upgrade Frostline so the earlier migrations run first"
        ),
        apply_doc="""Create the billing link table if it is not there yet.

    Idempotent: a database that already has the table (because the
    migration ran, or a test applied the schema twice) is left
    alone. The link table references ``tempering_jobs`` and
    ``invoices``, so applying it before those exist is a real
    problem and raises instead of creating a dangling table.
    """,
        present_doc="""True when both tempering jobs and their billing links exist.

    Billing previews consult this before pricing tempering lines: a
    database that predates either migration simply has no tempering
    charges to bill, and storage billing must keep working there
    instead of failing on a missing table.
    """,
        require_doc="Raise a typed error when the billing link table is absent.",
    )
)
