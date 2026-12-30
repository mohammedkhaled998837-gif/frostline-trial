"""Schema for the FX reference-rate history.

:data:`FXHISTORY_DDL` is wired into the numbered migrations
(migration 57 in the append-only ``_DDL`` tuple in
``db_migrations.py``). :func:`apply_fxhistory_schema` also creates
the table directly (that is how the tests build their databases),
and service entry points call :func:`require_fxhistory_schema` so
an older database fails with a typed error instead of a raw
sqlite message.

Only one new table and its indexes are created; nothing existing is
altered. A row is one published reference rate for one ordered
currency pair on one date: ``rate_text`` is the exact decimal number
of quote-currency units one base-currency unit bought, stored as
canonical decimal text so no binary float ever rounds it. One rate
per pair per date keeps nearest-prior lookup deterministic; the
``source`` column records where that day's figure came from, and a
correction replaces the row's rate and source together.

This is the reference history only. The operational rates billing
converts at live in the currency register (``fx_rates`` windows);
nothing here reprices an invoice.

Dates are stored as ``YYYY-MM-DD`` text and timestamps as UTC ISO
strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

FXHISTORY_DDL = """
CREATE TABLE fx_reference_rates (
    id INTEGER PRIMARY KEY,
    base_currency TEXT NOT NULL,
    quote_currency TEXT NOT NULL,
    rate_date TEXT NOT NULL,
    rate_text TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (base_currency <> ''),
    CHECK (quote_currency <> ''),
    CHECK (base_currency <> quote_currency),
    CHECK (rate_date <> ''),
    CHECK (rate_text <> '')
);
CREATE UNIQUE INDEX idx_fx_reference_identity
    ON fx_reference_rates(base_currency, quote_currency, rate_date);
CREATE INDEX idx_fx_reference_pair_date
    ON fx_reference_rates(base_currency, quote_currency, rate_date DESC);
"""

FXHISTORY_TABLES: tuple[str, ...] = ("fx_reference_rates",)


apply_fxhistory_schema, fxhistory_present, require_fxhistory_schema = schema_functions(
    name="fxhistory",
    label="fx history",
    table_label="FX reference-rate",
    tables=FXHISTORY_TABLES,
    ddl=FXHISTORY_DDL,
    missing=(
        "fx history tables are missing from this database; "
        "upgrade Frostline so the fx history migration runs"
    ),
)
