"""Schema for shortfall tax rules and credit-note FX snapshots.

Two billing-completeness gaps close together, so they share one
migration. The builder appends :data:`BILLING_COMPLETENESS_DDL` to
the ``_DDL`` tuple in ``db_migrations.py`` (position is the
version); until that lands, :func:`apply_billing_completeness_schema`
applies it directly, which is how the tests build their databases.

* ``tax_rules`` is rebuilt with ``'shortfall'`` admitted to its
  ``charge_kind`` CHECK. Contract shortfall lines have priced tax
  through the jurisdiction ``all`` rule (or the rate-card fallback)
  only because no kind rule could name them; admitting the kind
  lets a jurisdiction tax shortfall at its own rate like tempering
  and detention already do. The rebuild follows SQLite's
  table-rebuild procedure, preserving every row and id, and
  re-running the script is harmless if a migration is retried.
* ``credit_note_currencies`` snapshots the currency a credit note
  reverses: the source invoice's currency and base currency, the
  FX rate that priced the invoice at its issue, and the credit
  amount converted at that rate into base minor units. A credit
  reverses an original charge, so it converts at the original
  rate even when that rate's window has since closed. Notes
  against invoices with no currency record (legacy, or base
  currency throughout) simply have no row here.

Service code consults :func:`billing_completeness_present` first:
a database that predates the migration issues credit notes exactly
as before, with no snapshot, instead of failing on a missing
table.
"""

from __future__ import annotations

import sqlite3

from frostline.errors import DatabaseError
from frostline.schema_common import require_tables, tables_present
from frostline.tax_schema import tax_rules_table_ddl

BILLING_COMPLETENESS_DDL = (
    """
PRAGMA foreign_keys = OFF;
BEGIN;
"""
    + tax_rules_table_ddl("tax_rules_new")
    + """;
INSERT INTO tax_rules_new
    (id, jurisdiction_id, charge_kind, rate_bps, valid_from,
     valid_to, status, note, created_at, retired_at)
SELECT id, jurisdiction_id, charge_kind, rate_bps, valid_from,
       valid_to, status, note, created_at, retired_at
FROM tax_rules;
DROP TABLE tax_rules;
ALTER TABLE tax_rules_new RENAME TO tax_rules;
CREATE INDEX idx_tax_rules_jurisdiction
    ON tax_rules(jurisdiction_id, charge_kind, status, valid_from);
CREATE TABLE IF NOT EXISTS credit_note_currencies (
    credit_note_id INTEGER PRIMARY KEY REFERENCES credit_notes(id),
    currency_code TEXT NOT NULL,
    base_currency_code TEXT NOT NULL,
    fx_rate_numerator INTEGER NOT NULL CHECK (fx_rate_numerator > 0),
    fx_rate_denominator INTEGER NOT NULL CHECK (fx_rate_denominator > 0),
    amount_base_cents INTEGER NOT NULL,
    snapshotted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_credit_note_currencies_currency
    ON credit_note_currencies(currency_code);
COMMIT;
PRAGMA foreign_keys = ON;
"""
)

BILLING_COMPLETENESS_TABLES: tuple[str, ...] = ("credit_note_currencies",)


def _shortfall_rule_admitted(conn: sqlite3.Connection) -> bool:
    """True when the live ``tax_rules`` CHECK already names shortfall."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tax_rules'"
    ).fetchone()
    return row is not None and "'shortfall'" in str(row[0])


def billing_completeness_present(conn: sqlite3.Connection) -> bool:
    """True when both halves of this migration are in place.

    Credit-note issuing consults this before snapshotting: a
    database that predates the migration has nowhere to record the
    snapshot, so notes issue exactly as they always have.
    """
    return tables_present(conn, BILLING_COMPLETENESS_TABLES) and _shortfall_rule_admitted(conn)


def apply_billing_completeness_schema(conn: sqlite3.Connection) -> None:
    """Rebuild ``tax_rules`` and create the credit snapshot table.

    Idempotent: a database that already has both halves (because
    the migration ran, or a test applied the schema twice) is left
    alone. The script needs ``tax_rules`` to rebuild and
    ``credit_notes`` to reference, so applying before those exist
    raises a typed error instead of creating dangling tables.
    """
    if billing_completeness_present(conn):
        return
    require_tables(
        conn,
        ("tax_rules", "credit_notes"),
        "billing completeness schema needs tax_rules and credit_notes; "
        "upgrade Frostline so the earlier migrations run first",
    )
    with conn:
        conn.executescript(BILLING_COMPLETENESS_DDL)


def require_billing_completeness_schema(conn: sqlite3.Connection) -> None:
    """Raise a typed error when the completeness migration is absent."""
    if not billing_completeness_present(conn):
        raise DatabaseError(
            "billing completeness migration has not run on this "
            "database; upgrade Frostline so shortfall tax rules and "
            "credit-note currency snapshots are available"
        )
