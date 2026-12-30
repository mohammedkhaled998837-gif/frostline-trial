"""Schema for the customer SLA unit (service levels per customer).

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`SLA_DDL` as the next migration in ``db_migrations.py``
(after maintenance, so migration 6 or later depending on merge
order) and bumps ``SCHEMA_VERSION`` to match::

    from frostline.sla_schema import SLA_DDL

    MIGRATION_6 = SLA_DDL
    MIGRATIONS = (..., (6, MIGRATION_6))   # and SCHEMA_VERSION = 6

Until that lands, :func:`apply_sla_schema` creates the table
directly (that is how the tests build their databases), and service
entry points call :func:`require_sla_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only one new table is created, pointing at the existing ``customers``
table; nothing existing is altered, so the script is safe on any
schema v1+ database. Targets are stored exactly: the OTIF target in
basis points (9500 = 95.00%), lead time in whole hours, excursion
tolerance in whole minutes.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

SLA_DDL = """
CREATE TABLE customer_service_levels (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL UNIQUE REFERENCES customers(id),
    dispatch_lead_hours INTEGER NOT NULL DEFAULT 24
        CHECK (dispatch_lead_hours > 0 AND dispatch_lead_hours <= 8760),
    otif_target_bp INTEGER NOT NULL DEFAULT 9500
        CHECK (otif_target_bp >= 0 AND otif_target_bp <= 10000),
    excursion_tolerance_minutes INTEGER NOT NULL DEFAULT 120
        CHECK (excursion_tolerance_minutes >= 0
               AND excursion_tolerance_minutes <= 525600),
    effective_from TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_customer_service_levels_customer
    ON customer_service_levels(customer_id);
"""

SLA_TABLES: tuple[str, ...] = ("customer_service_levels",)


apply_sla_schema, sla_present, require_sla_schema = schema_functions(
    name="sla",
    label="SLA",
    table_label="SLA",
    tables=SLA_TABLES,
    ddl=SLA_DDL,
    missing=(
        "customer SLA tables are missing from this database; "
        "upgrade Frostline so the SLA migration runs"
    ),
)
