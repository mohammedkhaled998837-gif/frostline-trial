"""Performance indexes for the hot read paths (round 5, unit 6).

Each index below was justified with ``EXPLAIN QUERY PLAN`` against a
seeded dataset (200 locations, 2,000 lots, 20,000 movements, 2,000
orders/invoices/receipts) where the query previously scanned the whole
table; ``tests/test_performance.py`` pins the plans and timings. The
DDL is deliberately *not* wired into the migrations yet: the builder
adds :data:`INDEXES_DDL` as the next numbered migration and bumps
``SCHEMA_VERSION``. Until then :func:`apply_indexes` creates the
indexes directly, which is how the performance tests build their
databases.

Wiring for the builder, in ``db_migrations.py``::

    from frostline.indexes_schema import INDEXES_DDL

    MIGRATION_N = INDEXES_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Every statement is ``CREATE INDEX IF NOT EXISTS`` over existing
tables, so the migration is safe and idempotent on any schema version
that already has the base tables (v1 and later; the payments and
damage tables are v1, credit tables are not touched here).
"""

from __future__ import annotations

import sqlite3

INDEXES_DDL = """
CREATE INDEX IF NOT EXISTS idx_lots_status_expiry
    ON lots(status, expiry_date);
CREATE INDEX IF NOT EXISTS idx_receipts_expected_day
    ON receipts(substr(expected_at, 1, 10), status);
CREATE INDEX IF NOT EXISTS idx_invoices_status_amounts
    ON invoices(status, total_cents, paid_cents);
CREATE INDEX IF NOT EXISTS idx_excursions_status_severity
    ON excursions(status, severity);
CREATE INDEX IF NOT EXISTS idx_movements_created_kind
    ON movements(created_at, kind);
CREATE INDEX IF NOT EXISTS idx_movements_day_kind
    ON movements(substr(created_at, 1, 10), kind);
CREATE INDEX IF NOT EXISTS idx_payments_invoice_received
    ON payments(invoice_id, received_at);
CREATE INDEX IF NOT EXISTS idx_damage_events_lot_status
    ON damage_events(lot_id, status);
CREATE INDEX IF NOT EXISTS idx_counts_location_status
    ON counts(location_id, status, completed_at);
CREATE INDEX IF NOT EXISTS idx_allocations_lot_status
    ON allocations(lot_id, status);
CREATE INDEX IF NOT EXISTS idx_orders_status_ship
    ON orders(status, requested_ship_at);
"""

INDEX_NAMES = (
    "idx_lots_status_expiry",
    "idx_receipts_expected_day",
    "idx_invoices_status_amounts",
    "idx_excursions_status_severity",
    "idx_movements_created_kind",
    "idx_movements_day_kind",
    "idx_payments_invoice_received",
    "idx_damage_events_lot_status",
    "idx_counts_location_status",
    "idx_allocations_lot_status",
    "idx_orders_status_ship",
)

__all__ = ["INDEXES_DDL", "INDEX_NAMES", "apply_indexes", "indexes_present"]


def apply_indexes(conn: sqlite3.Connection) -> None:
    """Create the performance indexes if they do not exist yet."""
    conn.executescript(INDEXES_DDL)
    conn.commit()


def indexes_present(conn: sqlite3.Connection) -> bool:
    """True when every performance index exists on this database."""
    placeholders = ", ".join("?" for _ in INDEX_NAMES)
    row = conn.execute(
        f"SELECT COUNT(*) FROM sqlite_master WHERE type = 'index' "  # noqa: S608
        f"AND name IN ({placeholders})",
        INDEX_NAMES,
    ).fetchone()
    return bool(row) and int(row[0]) == len(INDEX_NAMES)
