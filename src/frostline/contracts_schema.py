"""Schema for customer contracts and volume rate tiers.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`CONTRACTS_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.contracts_schema import CONTRACTS_DDL

    MIGRATION_N = CONTRACTS_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_contracts_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_contracts_schema` so an older
database fails with a typed error instead of a raw sqlite message.
Billing previews are the one exception: they consult
:func:`contracts_present` and simply price from the rate card when
the tables are absent, so storage billing keeps working on a
database that predates contracts.

Two new tables. A contract binds one customer to a validity window,
a committed minimum volume in units per month, and an optional SLA
reference carried as data (the SLA terms themselves live in the SLA
domain; the contract only names which agreement it was sold under).
Tier rows price volume: when a billing period's stored unit-days
reach a tier's threshold, that tier's non-null rates override the
rate card field by field, so a tier may discount storage alone and
leave handling on the card. Nothing existing is altered, so the
script is safe on any database that already has ``customers``.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

CONTRACTS_DDL = """
CREATE TABLE customer_contracts (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'active', 'expired', 'cancelled')),
    valid_from TEXT NOT NULL,
    valid_to TEXT NOT NULL,
    committed_units_per_month INTEGER NOT NULL DEFAULT 0
        CHECK (committed_units_per_month >= 0),
    shortfall_fee_bps INTEGER NOT NULL DEFAULT 0
        CHECK (shortfall_fee_bps BETWEEN 0 AND 10000),
    sla_reference TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    renewed_from_id INTEGER REFERENCES customer_contracts(id),
    created_by TEXT NOT NULL DEFAULT 'operator',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    activated_at TEXT NOT NULL DEFAULT '',
    terminated_at TEXT NOT NULL DEFAULT '',
    termination_reason TEXT NOT NULL DEFAULT '',
    CHECK (valid_to >= valid_from),
    CHECK (status NOT IN ('active', 'expired') OR activated_at <> ''),
    CHECK (status <> 'cancelled'
           OR (terminated_at <> '' AND termination_reason <> ''))
);
CREATE INDEX idx_customer_contracts_customer
    ON customer_contracts(customer_id, status, valid_from);
CREATE INDEX idx_customer_contracts_status
    ON customer_contracts(status, valid_to);

CREATE TABLE contract_tiers (
    id INTEGER PRIMARY KEY,
    contract_id INTEGER NOT NULL REFERENCES customer_contracts(id),
    min_unit_days INTEGER NOT NULL CHECK (min_unit_days > 0),
    storage_cents_per_unit_day INTEGER
        CHECK (storage_cents_per_unit_day IS NULL
               OR storage_cents_per_unit_day >= 0),
    receiving_cents_per_unit INTEGER
        CHECK (receiving_cents_per_unit IS NULL
               OR receiving_cents_per_unit >= 0),
    picking_cents_per_unit INTEGER
        CHECK (picking_cents_per_unit IS NULL
               OR picking_cents_per_unit >= 0),
    shipping_cents_per_order INTEGER
        CHECK (shipping_cents_per_order IS NULL
               OR shipping_cents_per_order >= 0),
    UNIQUE (contract_id, min_unit_days),
    CHECK (storage_cents_per_unit_day IS NOT NULL
           OR receiving_cents_per_unit IS NOT NULL
           OR picking_cents_per_unit IS NOT NULL
           OR shipping_cents_per_order IS NOT NULL)
);
CREATE INDEX idx_contract_tiers_contract
    ON contract_tiers(contract_id, min_unit_days);
"""

CONTRACTS_TABLES: tuple[str, ...] = ("customer_contracts", "contract_tiers")


apply_contracts_schema, contracts_present, require_contracts_schema = schema_functions(
    name="contracts",
    label="contracts",
    table_label="contract",
    tables=CONTRACTS_TABLES,
    ddl=CONTRACTS_DDL,
    missing=(
        "contract tables are missing from this database; "
        "upgrade Frostline so the contracts migration runs"
    ),
    plural=True,
)
