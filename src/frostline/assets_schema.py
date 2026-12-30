"""Schema for the fixed-asset register and depreciation.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`ASSETS_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.assets_schema import ASSETS_DDL

    MIGRATION_N = ASSETS_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_assets_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_assets_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is altered,
so the script is safe on any database that already has ``sites``.

Model notes:

- An asset is a capitalised thing the warehouse owns for years: a
  compressor, a forklift, racking, a building improvement. It has a
  code, a category, an optional site, an acquisition date and cost
  in exact cents, a salvage (residual) value, a useful life in
  months, and a depreciation method: straight-line, or
  declining-balance at an annual rate in basis points.
- ``equipment_code`` is plain text naming the maintenance equipment
  record for the same machine, when there is one. It is deliberately
  not a foreign key: the register must stay readable for assets that
  were never maintenance equipment, and for equipment records that
  are later archived.
- Depreciation itself is not stored row by row. The schedule is a
  pure function of the asset row plus its revaluations and disposal,
  recomputed exactly in cents whenever it is asked for, so the
  register can never disagree with its own journal.
- A revaluation restates the book value from the start of its month
  (up or down) and optionally resets the remaining life; the ledger
  row keeps the previous value and the delta so the movement can be
  audited and journalled. One revaluation per asset per month.
- Disposal is terminal: kind (sale, scrap, write-off), date,
  proceeds in cents, and the gain or loss against book value frozen
  at disposal time.

Dates are plain ``YYYY-MM-DD``; money is integer cents throughout.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

ASSETS_DDL = """
CREATE TABLE fixed_assets (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL
        CHECK (category IN ('refrigeration', 'handling', 'vehicles',
                            'building', 'it', 'furniture', 'other')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'disposed')),
    site_id INTEGER REFERENCES sites(id),
    equipment_code TEXT NOT NULL DEFAULT '',
    acquired_on TEXT NOT NULL,
    cost_cents INTEGER NOT NULL CHECK (cost_cents > 0),
    salvage_cents INTEGER NOT NULL DEFAULT 0
        CHECK (salvage_cents >= 0 AND salvage_cents < cost_cents),
    useful_life_months INTEGER NOT NULL
        CHECK (useful_life_months BETWEEN 1 AND 600),
    method TEXT NOT NULL DEFAULT 'straight_line'
        CHECK (method IN ('straight_line', 'declining_balance')),
    declining_rate_bp INTEGER NOT NULL DEFAULT 0
        CHECK (declining_rate_bp BETWEEN 0 AND 10000),
    disposed_on TEXT NOT NULL DEFAULT '',
    disposal_kind TEXT NOT NULL DEFAULT ''
        CHECK (disposal_kind IN ('', 'sale', 'scrap', 'write_off')),
    proceeds_cents INTEGER NOT NULL DEFAULT 0 CHECK (proceeds_cents >= 0),
    gain_loss_cents INTEGER,
    disposal_note TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (method <> 'declining_balance' OR declining_rate_bp > 0),
    CHECK (method <> 'straight_line' OR declining_rate_bp = 0),
    CHECK (status <> 'disposed' OR disposed_on <> ''),
    CHECK (status <> 'disposed' OR disposal_kind <> ''),
    CHECK (status <> 'disposed' OR gain_loss_cents IS NOT NULL),
    CHECK (status <> 'active' OR disposed_on = '')
);
CREATE INDEX idx_fixed_assets_status_category
    ON fixed_assets(status, category);
CREATE INDEX idx_fixed_assets_site ON fixed_assets(site_id);
CREATE INDEX idx_fixed_assets_acquired ON fixed_assets(acquired_on);

CREATE TABLE asset_revaluations (
    id INTEGER PRIMARY KEY,
    asset_id INTEGER NOT NULL REFERENCES fixed_assets(id),
    revalued_on TEXT NOT NULL,
    previous_book_cents INTEGER NOT NULL CHECK (previous_book_cents >= 0),
    new_book_cents INTEGER NOT NULL CHECK (new_book_cents >= 0),
    delta_cents INTEGER NOT NULL,
    remaining_life_months INTEGER
        CHECK (remaining_life_months IS NULL
               OR remaining_life_months BETWEEN 1 AND 600),
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (delta_cents = new_book_cents - previous_book_cents),
    UNIQUE (asset_id, revalued_on)
);
CREATE INDEX idx_asset_revaluations_asset
    ON asset_revaluations(asset_id, revalued_on);
"""

ASSETS_TABLES: tuple[str, ...] = ("fixed_assets", "asset_revaluations")


apply_assets_schema, assets_present, require_assets_schema = schema_functions(
    name="assets",
    label="asset",
    table_label="asset",
    tables=ASSETS_TABLES,
    ddl=ASSETS_DDL,
    missing=(
        "asset tables are missing from this database; upgrade Frostline so the asset migration runs"
    ),
    plural=True,
)
