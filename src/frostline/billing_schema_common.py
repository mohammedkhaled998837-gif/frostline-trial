"""Schema fragments shared by the fixed-charge billing migrations.

Leaf module: the numbered migrations import the domain schema
modules, so anything they share must not import back into the
package.
"""

from __future__ import annotations


def invoice_lines_rebuild_ddl(extra_kinds: tuple[str, ...]) -> str:
    """DDL rebuilding ``invoice_lines`` with extra kinds admitted.

    Follows SQLite's table-rebuild procedure (foreign keys off,
    copy, drop, rename, re-index), preserving every row and id so
    references keep pointing at the same lines. The caller appends
    its own table creation and the closing ``COMMIT`` /
    ``PRAGMA foreign_keys = ON``.
    """
    # Kinds are internal constants from the domain schema modules,
    # never operator input; refuse anything that is not a plain
    # lowercase identifier before interpolating it into DDL.
    for kind in extra_kinds:
        if not kind.isidentifier() or kind != kind.lower():
            raise ValueError(f"invalid invoice line kind: {kind!r}")
    kinds = ", ".join(f"'{kind}'" for kind in extra_kinds)
    return (
        """
PRAGMA foreign_keys = OFF;
BEGIN;
CREATE TABLE invoice_lines_new (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    kind TEXT NOT NULL CHECK (kind IN (
        'storage', 'receiving', 'picking', 'shipping', 'adjustment',
        'minimum', """
        + kinds
        + """)),
    description TEXT NOT NULL,
    qty_units INTEGER NOT NULL DEFAULT 0,
    unit_cents INTEGER NOT NULL DEFAULT 0,
    amount_cents INTEGER NOT NULL
);
INSERT INTO invoice_lines_new
    (id, invoice_id, kind, description, qty_units, unit_cents, amount_cents)
SELECT id, invoice_id, kind, description, qty_units, unit_cents, amount_cents
FROM invoice_lines;
DROP TABLE invoice_lines;
ALTER TABLE invoice_lines_new RENAME TO invoice_lines;
CREATE INDEX idx_invoice_lines_invoice ON invoice_lines(invoice_id);
"""
    )


# Closing columns of every charge-once billing link table, after its
# own measured columns: the charge, its claim stamps, and the
# release. Byte-identical in each migration that embeds it.
CHARGE_LINK_TAIL_DDL = """    charge_cents INTEGER NOT NULL CHECK (charge_cents > 0),
    billed_at TEXT NOT NULL,
    billed_by TEXT NOT NULL DEFAULT 'operator',
    released_at TEXT NOT NULL DEFAULT '',
    released_by TEXT NOT NULL DEFAULT '',
    release_reason TEXT NOT NULL DEFAULT '',
    CHECK (released_at = '' OR release_reason <> '')
);
"""
