"""Schema for billing contract commitment shortfall fees.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`SHORTFALL_BILLING_DDL` as the next migration in
``db_migrations.py`` (after the EDI migration, so 25 at the time of
writing) and bumps ``SCHEMA_VERSION``::

    from frostline.shortfall_billing_schema import SHORTFALL_BILLING_DDL

    MIGRATION_N = SHORTFALL_BILLING_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_shortfall_billing_schema` creates the
table directly (that is how the tests build their databases), and
service entry points that must have it call
:func:`require_shortfall_billing_schema` so an older database fails
with a typed error instead of a raw sqlite message.

One table settles the charge-once question, mirroring
``tempering_job_billing`` and ``dock_detention_billing``:
``contract_shortfall_billing`` links a charged contract-month to the
invoice that charged it. A contract-month may be billed, released
when that invoice was voided, and billed again, but the partial
unique index guarantees at most one active (unreleased) link per
contract and calendar month -- the database-level statement of
"chargeable once only". The shortfall unit-days, storage rate, fee
basis points, and charge are copied onto the link at claim time as
a reconciliation snapshot; all four are re-derived from the
contract and the movement ledger before the link is written, so a
disagreement means the database was edited by hand.

The script also rebuilds ``invoice_lines`` with ``'shortfall'``
added to its ``kind`` CHECK (``'tempering'`` and ``'detention'``
stay), following SQLite's table-rebuild procedure. The rebuild
preserves every row and id, and re-running the script is harmless
if a migration is ever retried. ``customer_contracts`` itself is
never altered.
"""

from __future__ import annotations

from frostline.billing_schema_common import CHARGE_LINK_TAIL_DDL, invoice_lines_rebuild_ddl
from frostline.schema_common import schema_functions

SHORTFALL_BILLING_DDL = (
    invoice_lines_rebuild_ddl(("tempering", "detention", "shortfall"))
    + """CREATE TABLE IF NOT EXISTS contract_shortfall_billing (
    id INTEGER PRIMARY KEY,
    contract_id INTEGER NOT NULL REFERENCES customer_contracts(id),
    month TEXT NOT NULL
        CHECK (month GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'),
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    shortfall_unit_days INTEGER NOT NULL CHECK (shortfall_unit_days > 0),
    storage_rate_cents INTEGER NOT NULL CHECK (storage_rate_cents >= 0),
    fee_bps INTEGER NOT NULL CHECK (fee_bps BETWEEN 1 AND 10000),
"""
    + CHARGE_LINK_TAIL_DDL
    + """CREATE UNIQUE INDEX IF NOT EXISTS idx_shortfall_billing_active_month
    ON contract_shortfall_billing(contract_id, month) WHERE released_at = '';
CREATE INDEX IF NOT EXISTS idx_shortfall_billing_invoice
    ON contract_shortfall_billing(invoice_id);
COMMIT;
PRAGMA foreign_keys = ON;
"""
)

SHORTFALL_BILLING_TABLES: tuple[str, ...] = ("contract_shortfall_billing",)


apply_shortfall_billing_schema, shortfall_billing_present, require_shortfall_billing_schema = (
    schema_functions(
        name="shortfall_billing",
        tables=SHORTFALL_BILLING_TABLES,
        ddl=SHORTFALL_BILLING_DDL,
        missing=(
            "shortfall billing table is missing from this database; "
            "upgrade Frostline so the shortfall billing migration runs"
        ),
        present_tables=("customer_contracts", *SHORTFALL_BILLING_TABLES),
        prerequisites=("customer_contracts", "invoices"),
        prerequisite_missing=(
            "shortfall billing schema needs customer_contracts and "
            "invoices; upgrade Frostline so the earlier migrations "
            "run first"
        ),
        apply_doc="""Create the shortfall billing table if it is not there yet.

    Idempotent: a database that already has the table (because the
    migration ran, or a test applied the schema twice) is left
    alone. The table references ``customer_contracts`` and
    ``invoices``, so applying before those exist is a real problem
    and raises instead of creating a dangling table.
    """,
        present_doc="""True when contracts and the shortfall billing table exist.

    Billing previews consult this before pricing shortfall lines: a
    database that predates either migration simply has no shortfall
    charges to bill, and storage billing must keep working there
    instead of failing on a missing table.
    """,
        require_doc="Raise a typed error when the shortfall billing table is absent.",
    )
)
