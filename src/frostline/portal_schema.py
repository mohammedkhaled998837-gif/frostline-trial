"""Schema for the customer statement-pack registry.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`PORTAL_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.portal_schema import PORTAL_DDL

    MIGRATION_N = PORTAL_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_portal_schema` creates the table
directly (that is how the tests build their databases), and the
registry entry points call :func:`require_portal_schema` so an older
database fails with a typed error instead of a raw sqlite message.
Building a pack document or a customer summary is a pure read over
the billing, storage, and SLA domains and does not need the
registry, so those paths deliberately do not require it.

One new table. A pack row records that a deterministic statement
bundle was generated for one customer and period: its content hash
(the SHA-256 over the manifest's per-file checksums), where it was
written, and the balances it closed with. The unique key is
customer + period + content hash, so regenerating an unchanged pack
finds the existing row instead of minting a second number, while a
pack whose contents moved (a late payment, a corrected invoice)
registers as a new pack for the same period and the older row stays
as history. Nothing existing is altered, so the script is safe on
any database that already has ``customers``.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

PORTAL_DDL = """
CREATE TABLE portal_packs (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64),
    file_count INTEGER NOT NULL CHECK (file_count > 0),
    total_bytes INTEGER NOT NULL CHECK (total_bytes >= 0),
    opening_balance_cents INTEGER NOT NULL,
    closing_balance_cents INTEGER NOT NULL,
    net_owed_cents INTEGER NOT NULL,
    directory TEXT NOT NULL DEFAULT '',
    generated_by TEXT NOT NULL DEFAULT 'operator',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (period_end >= period_start),
    UNIQUE (customer_id, period_start, period_end, content_sha256)
);
CREATE INDEX idx_portal_packs_customer
    ON portal_packs(customer_id, period_end, id);
CREATE INDEX idx_portal_packs_period
    ON portal_packs(period_start, period_end, customer_id);
"""

PORTAL_TABLES: tuple[str, ...] = ("portal_packs",)


apply_portal_schema, portal_present, require_portal_schema = schema_functions(
    name="portal",
    label="portal pack registry",
    table_label="pack registry",
    tables=PORTAL_TABLES,
    ddl=PORTAL_DDL,
    missing=(
        "portal pack registry is missing from this database; "
        "upgrade Frostline so the portal migration runs"
    ),
)
