"""Schema for the customer returns unit (RMAs).

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`RETURNS_DDL` as the next migration in ``db_migrations.py``
(after the indexes migration, so migration 9 or later depending on
merge order) and bumps ``SCHEMA_VERSION`` to match::

    from frostline.returns_schema import RETURNS_DDL

    MIGRATION_9 = RETURNS_DDL
    MIGRATIONS = (..., (9, MIGRATION_9))   # and SCHEMA_VERSION = 9

Until that lands, :func:`apply_returns_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_returns_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Two new tables point at the existing ``customers``, ``orders``,
``products``, ``lots``, and ``locations`` tables; nothing existing is
altered, so the script is safe on any schema v1+ database. Money is
integer cents and the restocking fee is basis points, matching the
billing conventions. Line quantities are denormalized counters
(received / restocked / quarantined / disposed) guarded by CHECKs so
the database itself refuses a disposition larger than what arrived;
the stock and movement ledger remain the source of truth for units.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

RETURNS_DDL = """
CREATE TABLE return_authorizations (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_id INTEGER REFERENCES orders(id),
    status TEXT NOT NULL DEFAULT 'authorized'
        CHECK (status IN ('authorized', 'received', 'inspected',
                          'closed', 'cancelled')),
    reason TEXT NOT NULL,
    restock_fee_bp INTEGER NOT NULL DEFAULT 0
        CHECK (restock_fee_bp >= 0 AND restock_fee_bp <= 10000),
    suggested_credit_cents INTEGER NOT NULL DEFAULT 0
        CHECK (suggested_credit_cents >= 0),
    credit_note_number TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    authorized_at TEXT NOT NULL,
    received_at TEXT NOT NULL DEFAULT '',
    inspected_at TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_return_authorizations_customer
    ON return_authorizations(customer_id, status);
CREATE INDEX idx_return_authorizations_order
    ON return_authorizations(order_id);

CREATE TABLE return_lines (
    id INTEGER PRIMARY KEY,
    return_id INTEGER NOT NULL REFERENCES return_authorizations(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    expected_qty INTEGER NOT NULL CHECK (expected_qty > 0),
    received_qty INTEGER NOT NULL DEFAULT 0 CHECK (received_qty >= 0),
    restocked_qty INTEGER NOT NULL DEFAULT 0 CHECK (restocked_qty >= 0),
    quarantined_qty INTEGER NOT NULL DEFAULT 0 CHECK (quarantined_qty >= 0),
    disposed_qty INTEGER NOT NULL DEFAULT 0 CHECK (disposed_qty >= 0),
    unit_value_cents INTEGER NOT NULL DEFAULT 0 CHECK (unit_value_cents >= 0),
    lot_id INTEGER REFERENCES lots(id),
    restock_lot_id INTEGER REFERENCES lots(id),
    location_id INTEGER REFERENCES locations(id),
    expiry_date TEXT NOT NULL DEFAULT '',
    disposition_note TEXT NOT NULL DEFAULT '',
    UNIQUE (return_id, product_id),
    CHECK (received_qty <= expected_qty),
    CHECK (restocked_qty + quarantined_qty + disposed_qty <= received_qty)
);
CREATE INDEX idx_return_lines_return ON return_lines(return_id);
"""

RETURNS_TABLES: tuple[str, ...] = ("return_authorizations", "return_lines")


apply_returns_schema, returns_present, require_returns_schema = schema_functions(
    name="returns",
    label="returns",
    table_label="returns",
    tables=RETURNS_TABLES,
    ddl=RETURNS_DDL,
    missing=(
        "returns tables are missing from this database; "
        "upgrade Frostline so the returns migration runs"
    ),
    plural=True,
)
