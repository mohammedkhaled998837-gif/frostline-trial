"""Schema for suppliers, purchase orders, receipts, and payables.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`PURCHASING_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.purchasing_schema import PURCHASING_DDL

    MIGRATION_N = PURCHASING_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_purchasing_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_purchasing_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any current database.

Model notes:

- This is consumables purchasing (film, gloves, refrigerant, labels),
  not customer stock: lines name an item code as data and never touch
  lots or locations. Money is exact integer cents throughout.
- A purchase order is drafted, approved, then received against in as
  many deliveries as arrive. Receipts are an append-only ledger;
  ``qty_received``/``qty_rejected`` on the order line are the running
  totals the service maintains inside the same transaction, so the
  three-way match can read either source and agree.
- Over-receipt is recorded, not refused: a supplier who ships eleven
  against ten ordered has still shipped eleven, and the variance is
  exactly what the match report exists to show. Rejected units are
  counted apart and never satisfy the order.
- A supplier invoice names the purchase order it bills and carries
  its own lines, so price and quantity variances against the order
  are visible before anyone pays. Payments accumulate against the
  invoice; outstanding is always derived, never stored.
- Invoice numbers are the supplier's own, unique per supplier.

Dates are stored as ISO ``YYYY-MM-DD``; timestamps as UTC ISO.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

PURCHASING_DDL = """
CREATE TABLE suppliers (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    payment_terms_days INTEGER NOT NULL DEFAULT 30
        CHECK (payment_terms_days BETWEEN 0 AND 365),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'closed')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    closed_at TEXT NOT NULL DEFAULT '',
    CHECK (status <> 'closed' OR closed_at <> '')
);

CREATE TABLE purchase_orders (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'approved', 'partially_received',
                          'received', 'cancelled')),
    expected_at TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    approved_at TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '',
    CHECK (status NOT IN ('approved', 'partially_received', 'received')
           OR approved_at <> ''),
    CHECK (status <> 'cancelled' OR cancelled_at <> '')
);
CREATE INDEX idx_purchase_orders_supplier
    ON purchase_orders(supplier_id, status);
CREATE INDEX idx_purchase_orders_status ON purchase_orders(status, created_at);

CREATE TABLE purchase_order_lines (
    id INTEGER PRIMARY KEY,
    purchase_order_id INTEGER NOT NULL REFERENCES purchase_orders(id),
    line_no INTEGER NOT NULL CHECK (line_no > 0),
    item_code TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    qty_ordered INTEGER NOT NULL CHECK (qty_ordered > 0),
    unit_cents INTEGER NOT NULL CHECK (unit_cents >= 0),
    qty_received INTEGER NOT NULL DEFAULT 0 CHECK (qty_received >= 0),
    qty_rejected INTEGER NOT NULL DEFAULT 0 CHECK (qty_rejected >= 0),
    UNIQUE (purchase_order_id, line_no)
);
CREATE INDEX idx_po_lines_order ON purchase_order_lines(purchase_order_id);

CREATE TABLE purchase_receipts (
    id INTEGER PRIMARY KEY,
    purchase_order_id INTEGER NOT NULL REFERENCES purchase_orders(id),
    received_at TEXT NOT NULL,
    reference TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_purchase_receipts_order
    ON purchase_receipts(purchase_order_id, received_at);

CREATE TABLE purchase_receipt_lines (
    id INTEGER PRIMARY KEY,
    receipt_id INTEGER NOT NULL REFERENCES purchase_receipts(id),
    purchase_order_line_id INTEGER NOT NULL
        REFERENCES purchase_order_lines(id),
    qty_received INTEGER NOT NULL DEFAULT 0 CHECK (qty_received >= 0),
    qty_rejected INTEGER NOT NULL DEFAULT 0 CHECK (qty_rejected >= 0),
    CHECK (qty_received + qty_rejected > 0)
);
CREATE INDEX idx_purchase_receipt_lines_receipt ON purchase_receipt_lines(receipt_id);
CREATE INDEX idx_purchase_receipt_lines_po_line
    ON purchase_receipt_lines(purchase_order_line_id);

CREATE TABLE supplier_invoices (
    id INTEGER PRIMARY KEY,
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    purchase_order_id INTEGER NOT NULL REFERENCES purchase_orders(id),
    invoice_number TEXT NOT NULL,
    issued_at TEXT NOT NULL,
    due_at TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    voided_at TEXT NOT NULL DEFAULT '',
    void_reason TEXT NOT NULL DEFAULT '',
    CHECK (due_at >= issued_at),
    UNIQUE (supplier_id, invoice_number)
);
CREATE INDEX idx_supplier_invoices_supplier
    ON supplier_invoices(supplier_id, due_at);
CREATE INDEX idx_supplier_invoices_order
    ON supplier_invoices(purchase_order_id);

CREATE TABLE supplier_invoice_lines (
    id INTEGER PRIMARY KEY,
    supplier_invoice_id INTEGER NOT NULL REFERENCES supplier_invoices(id),
    purchase_order_line_id INTEGER REFERENCES purchase_order_lines(id),
    description TEXT NOT NULL DEFAULT '',
    qty INTEGER NOT NULL CHECK (qty > 0),
    unit_cents INTEGER NOT NULL CHECK (unit_cents >= 0)
);
CREATE INDEX idx_supplier_invoice_lines_invoice
    ON supplier_invoice_lines(supplier_invoice_id);
CREATE INDEX idx_supplier_invoice_lines_po_line
    ON supplier_invoice_lines(purchase_order_line_id);

CREATE TABLE supplier_payments (
    id INTEGER PRIMARY KEY,
    supplier_invoice_id INTEGER NOT NULL REFERENCES supplier_invoices(id),
    paid_at TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    reference TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_supplier_payments_invoice
    ON supplier_payments(supplier_invoice_id, paid_at);
"""

PURCHASING_TABLES: tuple[str, ...] = (
    "suppliers",
    "purchase_orders",
    "purchase_order_lines",
    "purchase_receipts",
    "purchase_receipt_lines",
    "supplier_invoices",
    "supplier_invoice_lines",
    "supplier_payments",
)


apply_purchasing_schema, purchasing_present, require_purchasing_schema = schema_functions(
    name="purchasing",
    label="purchasing",
    table_label="purchasing",
    tables=PURCHASING_TABLES,
    ddl=PURCHASING_DDL,
    missing=(
        "purchasing tables are missing from this database; "
        "upgrade Frostline so the purchasing migration runs"
    ),
    plural=True,
)
