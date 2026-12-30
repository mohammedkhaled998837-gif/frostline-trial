"""Schema for billing dock detention charges.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`DETENTION_BILLING_DDL` as the next migration in
``db_migrations.py`` (after the recall migration, so 19 at the time
of writing) and bumps ``SCHEMA_VERSION``::

    from frostline.detention_billing_schema import DETENTION_BILLING_DDL

    MIGRATION_N = DETENTION_BILLING_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_detention_billing_schema` creates the
tables directly (that is how the tests build their databases), and
service entry points that must have them call
:func:`require_detention_billing_schema` so an older database fails
with a typed error instead of a raw sqlite message.

Who pays detention is the one genuinely new question here. The
carrier whose truck overstayed is not a billing customer, and the
appointment itself names no customer -- only, sometimes, the receipt
or order it served, stored as data. Two tables settle it honestly:

* ``dock_detention_assignments`` is the operator's explicit answer:
  this appointment's detention bills to that customer. It wins over
  any derivation, because contracts differ -- sometimes the customer
  whose goods were on the truck pays, sometimes another party agreed
  to. Without an assignment, the payer is derived from the
  appointment reference (receipt or order) when that reference
  resolves locally; when neither applies the charge is *unassigned*:
  reported, aged, and never silently billed to anyone.
* ``dock_detention_billing`` links a charged appointment to the
  invoice that charged it, mirroring ``tempering_job_billing``: an
  appointment may be billed, released when that invoice was voided,
  and billed again, but the partial unique index guarantees at most
  one active (unreleased) link, the database-level statement of
  "chargeable once only". Minutes and charge are copied onto the
  link at claim time as a reconciliation snapshot; both are derived
  from the appointment's stored window, departure, and rate, so a
  disagreement means the database was edited by hand.

The script also rebuilds ``invoice_lines`` with ``'detention'``
added to its ``kind`` CHECK (``'tempering'`` stays), following
SQLite's table-rebuild procedure. The rebuild preserves every row
and id, and re-running the script is harmless if a migration is
ever retried. ``dock_appointments`` itself is never altered.
"""

from __future__ import annotations

from frostline.billing_schema_common import CHARGE_LINK_TAIL_DDL, invoice_lines_rebuild_ddl
from frostline.schema_common import schema_functions

DETENTION_BILLING_DDL = (
    invoice_lines_rebuild_ddl(("tempering", "detention"))
    + """CREATE TABLE IF NOT EXISTS dock_detention_assignments (
    appointment_id INTEGER PRIMARY KEY REFERENCES dock_appointments(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    assigned_at TEXT NOT NULL,
    assigned_by TEXT NOT NULL DEFAULT 'operator',
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS dock_detention_billing (
    id INTEGER PRIMARY KEY,
    appointment_id INTEGER NOT NULL REFERENCES dock_appointments(id),
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    detention_minutes INTEGER NOT NULL CHECK (detention_minutes > 0),
"""
    + CHARGE_LINK_TAIL_DDL
    + """CREATE UNIQUE INDEX IF NOT EXISTS idx_detention_billing_active_appointment
    ON dock_detention_billing(appointment_id) WHERE released_at = '';
CREATE INDEX IF NOT EXISTS idx_detention_billing_invoice
    ON dock_detention_billing(invoice_id);
COMMIT;
PRAGMA foreign_keys = ON;
"""
)

DETENTION_BILLING_TABLES: tuple[str, ...] = (
    "dock_detention_assignments",
    "dock_detention_billing",
)


apply_detention_billing_schema, detention_billing_present, require_detention_billing_schema = (
    schema_functions(
        name="detention_billing",
        tables=DETENTION_BILLING_TABLES,
        ddl=DETENTION_BILLING_DDL,
        missing=(
            "detention billing tables are missing from this database; "
            "upgrade Frostline so the detention billing migration runs"
        ),
        present_tables=("dock_appointments", *DETENTION_BILLING_TABLES),
        prerequisites=("dock_appointments", "customers", "invoices"),
        prerequisite_missing=(
            "detention billing schema needs dock_appointments, customers, "
            "and invoices; upgrade Frostline so the earlier migrations "
            "run first"
        ),
        apply_doc="""Create the detention billing tables if they are not there yet.

    Idempotent: a database that already has both tables (because the
    migration ran, or a test applied the schema twice) is left
    alone. The tables reference ``dock_appointments``, ``customers``,
    and ``invoices``, so applying before those exist is a real
    problem and raises instead of creating dangling tables.
    """,
        present_doc="""True when appointments and both detention billing tables exist.

    Billing previews consult this before pricing detention lines: a
    database that predates either migration simply has no detention
    charges to bill, and storage billing must keep working there
    instead of failing on a missing table.
    """,
        require_doc="Raise a typed error when the detention billing tables are absent.",
    )
)
