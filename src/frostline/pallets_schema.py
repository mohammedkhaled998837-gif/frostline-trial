"""Schema for the pallet unit (pallet types and the movement ledger).

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`PALLETS_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.pallets_schema import PALLETS_DDL

    MIGRATION_N = PALLETS_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_pallets_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_pallets_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created. Movements point at their
pallet type and optionally at a customer; receipt, order, and
transfer references are stored as data (kind plus code) rather than
foreign keys, because a pallet exchange note often names a document
from another system. Nothing existing is altered, so the script is
safe on any database that already has ``customers``.

Quantities are whole pallets and deposits are exact integer cents,
so balances and deposit liability never touch a float. The ledger is
append-only: corrections are new compensating movements, never edits,
which is why there is no status column on a movement.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

PALLETS_DDL = """
CREATE TABLE pallet_types (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    deposit_cents INTEGER NOT NULL DEFAULT 0 CHECK (deposit_cents >= 0),
    exchangeable INTEGER NOT NULL DEFAULT 1 CHECK (exchangeable IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'retired')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    retired_at TEXT NOT NULL DEFAULT '',
    CHECK (status <> 'retired' OR retired_at <> '')
);

CREATE TABLE pallet_movements (
    id INTEGER PRIMARY KEY,
    pallet_type_id INTEGER NOT NULL REFERENCES pallet_types(id),
    kind TEXT NOT NULL
        CHECK (kind IN ('received_in', 'shipped_out', 'returned',
                        'damaged', 'lost', 'repaired')),
    qty INTEGER NOT NULL CHECK (qty > 0),
    customer_id INTEGER REFERENCES customers(id),
    reference_kind TEXT NOT NULL DEFAULT ''
        CHECK (reference_kind IN ('', 'receipt', 'order', 'transfer', 'manual')),
    reference_code TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT 'operator',
    occurred_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK ((reference_kind = '') = (reference_code = '')),
    CHECK (kind NOT IN ('damaged', 'lost') OR reason <> '')
);
CREATE INDEX idx_pallet_movements_type_time
    ON pallet_movements(pallet_type_id, occurred_at, id);
CREATE INDEX idx_pallet_movements_customer
    ON pallet_movements(customer_id, pallet_type_id, occurred_at, id);
CREATE INDEX idx_pallet_movements_kind
    ON pallet_movements(kind, occurred_at);
"""

PALLETS_TABLES: tuple[str, ...] = (
    "pallet_types",
    "pallet_movements",
)


apply_pallets_schema, pallets_present, require_pallets_schema = schema_functions(
    name="pallets",
    label="pallet",
    table_label="pallet",
    tables=PALLETS_TABLES,
    ddl=PALLETS_DDL,
    missing=(
        "pallet tables are missing from this database; "
        "upgrade Frostline so the pallet migration runs"
    ),
    plural=True,
)
