"""Schema for multi-currency rate cards and FX rates.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`CURRENCY_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.currency_schema import CURRENCY_DDL

    MIGRATION_N = CURRENCY_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_currency_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_currency_schema` so an older
database fails with a typed error instead of a raw sqlite message.
Billing previews consult :func:`currency_present` first: a database
that predates the migration has no currency assignments, so every
rate card prices in the implicit base currency exactly as before.

Four new tables, nothing existing altered:

* ``currencies`` -- ISO code, name, and minor units (2 for cents,
  0 for yen-style currencies, 3 for dinar-style). Exactly one row
  may be flagged ``is_base``; that is the reporting currency every
  invoice total is also expressed in.
* ``fx_rates`` -- an exact rational rate (numerator/denominator)
  from one currency to another over an inclusive date window, where
  an empty ``valid_to`` is open-ended. The rate converts *major*
  units: 1 unit of ``from`` equals numerator/denominator units of
  ``to``. Minor-unit scaling is applied at conversion time.
* ``rate_card_currencies`` -- the currency a rate card prices in.
  A card with no row prices in the base currency, which is how every
  pre-existing card behaves.
* ``invoice_currencies`` -- the currency an invoice was generated
  in, plus the base-currency equivalent snapshotted when the
  invoice is issued: the FX rate that priced the snapshot and the
  converted subtotal/tax/total in base minor units. Drafts carry
  the currency with empty snapshot fields; adjustments before issue
  therefore never leave a stale equivalent behind.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

CURRENCY_DDL = """
CREATE TABLE currencies (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    minor_units INTEGER NOT NULL DEFAULT 2
        CHECK (minor_units >= 0 AND minor_units <= 4),
    is_base INTEGER NOT NULL DEFAULT 0 CHECK (is_base IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'retired')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    retired_at TEXT NOT NULL DEFAULT '',
    CHECK (status <> 'retired' OR retired_at <> ''),
    CHECK (is_base = 0 OR status = 'active')
);
CREATE UNIQUE INDEX idx_currencies_one_base
    ON currencies(is_base) WHERE is_base = 1;

CREATE TABLE fx_rates (
    id INTEGER PRIMARY KEY,
    from_currency_id INTEGER NOT NULL REFERENCES currencies(id),
    to_currency_id INTEGER NOT NULL REFERENCES currencies(id),
    rate_numerator INTEGER NOT NULL CHECK (rate_numerator > 0),
    rate_denominator INTEGER NOT NULL CHECK (rate_denominator > 0),
    valid_from TEXT NOT NULL,
    valid_to TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'retired')),
    created_at TEXT NOT NULL,
    retired_at TEXT NOT NULL DEFAULT '',
    CHECK (from_currency_id <> to_currency_id),
    CHECK (valid_to = '' OR valid_to >= valid_from),
    CHECK (status <> 'retired' OR retired_at <> '')
);
CREATE INDEX idx_fx_rates_pair
    ON fx_rates(from_currency_id, to_currency_id, status, valid_from);

CREATE TABLE rate_card_currencies (
    rate_card_id INTEGER PRIMARY KEY REFERENCES rate_cards(id),
    currency_id INTEGER NOT NULL REFERENCES currencies(id),
    assigned_at TEXT NOT NULL
);
CREATE INDEX idx_rate_card_currencies_currency
    ON rate_card_currencies(currency_id);

CREATE TABLE invoice_currencies (
    invoice_id INTEGER PRIMARY KEY REFERENCES invoices(id),
    currency_code TEXT NOT NULL,
    base_currency_code TEXT NOT NULL,
    fx_rate_numerator INTEGER,
    fx_rate_denominator INTEGER,
    subtotal_base_cents INTEGER,
    tax_base_cents INTEGER,
    total_base_cents INTEGER,
    snapshotted_at TEXT NOT NULL DEFAULT '',
    CHECK ((snapshotted_at = '' AND fx_rate_numerator IS NULL
            AND total_base_cents IS NULL)
        OR (snapshotted_at <> '' AND fx_rate_numerator > 0
            AND fx_rate_denominator > 0 AND total_base_cents IS NOT NULL))
);
CREATE INDEX idx_invoice_currencies_currency
    ON invoice_currencies(currency_code);
"""

CURRENCY_TABLES: tuple[str, ...] = (
    "currencies",
    "fx_rates",
    "rate_card_currencies",
    "invoice_currencies",
)


apply_currency_schema, currency_present, require_currency_schema = schema_functions(
    name="currency",
    label="currency",
    table_label="currency",
    tables=CURRENCY_TABLES,
    ddl=CURRENCY_DDL,
    missing=(
        "currency tables are missing from this database; "
        "upgrade Frostline so the currency migration runs"
    ),
    plural=True,
)
