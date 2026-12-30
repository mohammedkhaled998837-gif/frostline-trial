"""Schema for jurisdiction tax rules and customer tax profiles.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`TAX_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.tax_schema import TAX_DDL

    MIGRATION_N = TAX_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_tax_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_tax_schema` so an older database
fails with a typed error instead of a raw sqlite message. Billing
previews consult :func:`tax_present` first: a database that predates
the migration simply has no profiles, so every customer prices at
the rate-card tax rate exactly as before.

Four new tables. A jurisdiction is a named tax authority area; its
rules price one charge kind (or ``all`` kinds) at an exact basis
point rate over an inclusive date window, where an empty
``valid_to`` is open-ended. A customer profile points the customer
at one jurisdiction and optionally records an exemption certificate
with its expiry. ``invoice_tax_lines`` snapshots the per-kind tax
breakdown of every invoice priced under a profile -- jurisdiction
code, rate, taxable amount, and tax in exact cents -- so the tax
report reconciles from issued invoices even after rules change or
a jurisdiction is retired. Nothing existing is altered, so the
script is safe on any database that already has ``customers`` and
``invoices``.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

# The retire-instead-of-delete columns a jurisdiction and its
# rules share; one definition so the two tables retire the same way.
_RETIRED_COLUMNS = """\
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'retired')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    retired_at TEXT NOT NULL DEFAULT '',
"""


def tax_rules_table_ddl(table_name: str) -> str:
    """The ``tax_rules`` table definition under a given name.

    Shared with the billing-completeness migration, which rebuilds
    the table as ``tax_rules_new`` to admit the ``shortfall`` kind
    on databases created before it existed; one definition keeps
    the rebuilt table identical to a fresh one. The name is an
    internal constant, never operator input.
    """
    if table_name not in ("tax_rules", "tax_rules_new"):
        raise ValueError(f"invalid tax rules table name: {table_name!r}")
    return f"""CREATE TABLE {table_name} (
    id INTEGER PRIMARY KEY,
    jurisdiction_id INTEGER NOT NULL REFERENCES tax_jurisdictions(id),
    charge_kind TEXT NOT NULL CHECK (charge_kind IN (
        'all', 'storage', 'receiving', 'picking', 'shipping',
        'minimum', 'adjustment', 'tempering', 'detention',
        'shortfall')),
    rate_bps INTEGER NOT NULL CHECK (rate_bps >= 0 AND rate_bps <= 10000),
    valid_from TEXT NOT NULL,
    valid_to TEXT NOT NULL DEFAULT '',
{_RETIRED_COLUMNS}    CHECK (valid_to = '' OR valid_to >= valid_from),
    CHECK (status <> 'retired' OR retired_at <> '')
)"""


TAX_DDL = (
    f"""
CREATE TABLE tax_jurisdictions (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
{_RETIRED_COLUMNS}    CHECK (status <> 'retired' OR retired_at <> '')
);

"""
    + tax_rules_table_ddl("tax_rules")
    + """;
CREATE INDEX idx_tax_rules_jurisdiction
    ON tax_rules(jurisdiction_id, charge_kind, status, valid_from);

CREATE TABLE customer_tax_profiles (
    customer_id INTEGER PRIMARY KEY REFERENCES customers(id),
    jurisdiction_id INTEGER NOT NULL REFERENCES tax_jurisdictions(id),
    exempt INTEGER NOT NULL DEFAULT 0 CHECK (exempt IN (0, 1)),
    exemption_certificate TEXT NOT NULL DEFAULT '',
    exemption_expires_on TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    CHECK (exempt = 0 OR (exemption_certificate <> ''
                          AND exemption_expires_on <> ''))
);
CREATE INDEX idx_customer_tax_profiles_jurisdiction
    ON customer_tax_profiles(jurisdiction_id);

CREATE TABLE invoice_tax_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    jurisdiction_code TEXT NOT NULL,
    charge_kind TEXT NOT NULL,
    taxable_cents INTEGER NOT NULL,
    rate_bps INTEGER NOT NULL CHECK (rate_bps >= 0 AND rate_bps <= 10000),
    tax_cents INTEGER NOT NULL,
    source TEXT NOT NULL
        CHECK (source IN ('rule', 'all_rule', 'rate_card', 'exempt')),
    reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_invoice_tax_lines_invoice
    ON invoice_tax_lines(invoice_id);
CREATE INDEX idx_invoice_tax_lines_jurisdiction
    ON invoice_tax_lines(jurisdiction_code, charge_kind);
"""
)

TAX_TABLES: tuple[str, ...] = (
    "tax_jurisdictions",
    "tax_rules",
    "customer_tax_profiles",
    "invoice_tax_lines",
)


apply_tax_schema, tax_present, require_tax_schema = schema_functions(
    name="tax",
    label="tax",
    table_label="tax",
    tables=TAX_TABLES,
    ddl=TAX_DDL,
    missing=(
        "tax tables are missing from this database; upgrade Frostline so the tax migration runs"
    ),
    plural=True,
)
