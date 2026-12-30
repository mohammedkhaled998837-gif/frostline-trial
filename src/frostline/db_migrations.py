"""Numbered schema migrations for the Frostline database.

Each migration is a SQL script applied once, in version order, and
recorded in ``schema_migrations`` by :func:`frostline.db.migrate`.
Migrations are append-only history: never edit a released script.
To add one, import its DDL above and append it to ``_DDL`` at the
end; its position is its version and ``SCHEMA_VERSION`` follows.
"""

from __future__ import annotations

from frostline.api_keys_schema import API_KEYS_DDL
from frostline.assethold_schema import ASSETHOLD_DDL
from frostline.assets_schema import ASSETS_DDL
from frostline.audit_indexes_schema import AUDIT_INDEXES_DDL
from frostline.billing_completeness_schema import BILLING_COMPLETENESS_DDL
from frostline.blackout_schema import BLACKOUT_DDL
from frostline.budgets_schema import BUDGETS_DDL
from frostline.calibremind_schema import CALIBREMIND_DDL
from frostline.chamberbudget_schema import CHAMBERBUDGET_DDL
from frostline.chamberhold_schema import CHAMBERHOLD_DDL
from frostline.claims_schema import CLAIMS_DDL
from frostline.contacts_schema import CONTACTS_DDL
from frostline.containerhold_schema import CONTAINERHOLD_DDL
from frostline.contracts_schema import CONTRACTS_DDL
from frostline.count_policies_schema import COUNT_POLICIES_DDL
from frostline.credithold_schema import CREDITHOLD_DDL
from frostline.crossdock_schema import CROSSDOCK_DDL
from frostline.currency_schema import CURRENCY_DDL
from frostline.customerhold_schema import CUSTOMERHOLD_DDL
from frostline.defrost_schema import DEFROST_DDL
from frostline.detention_billing_schema import DETENTION_BILLING_DDL
from frostline.dock_schema import DOCK_DDL
from frostline.documents_schema import DOCUMENTS_DDL
from frostline.doorhold_schema import DOORHOLD_DDL
from frostline.doormaint_schema import DOORMAINT_DDL
from frostline.edi_schema import EDI_DDL
from frostline.energy_schema import ENERGY_DDL
from frostline.flags_schema import FLAGS_DDL
from frostline.fxhistory_schema import FXHISTORY_DDL
from frostline.holidaypack_schema import HOLIDAYPACK_DDL
from frostline.holidays_schema import HOLIDAYS_DDL
from frostline.incidents_schema import INCIDENTS_DDL
from frostline.indexes_schema import INDEXES_DDL
from frostline.jobs_schema import JOBS_DDL
from frostline.labour_schema import LABOUR_DDL
from frostline.locationhold_schema import LOCATIONHOLD_DDL
from frostline.maintenance_schema import MAINTENANCE_DDL
from frostline.mapping_schema import MAPPING_DDL
from frostline.onboarding_schema import ONBOARDING_DDL
from frostline.operator_policy_schema import OPERATOR_POLICY_DDL
from frostline.pallethold_schema import PALLETHOLD_DDL
from frostline.pallets_schema import PALLETS_DDL
from frostline.permits_schema import PERMITS_DDL
from frostline.portal_schema import PORTAL_DDL
from frostline.portal_tokens_schema import PORTAL_TOKENS_DDL
from frostline.purchasing_schema import PURCHASING_DDL
from frostline.quality_schema import QUALITY_DDL
from frostline.quarantine_schema import QUARANTINE_DDL
from frostline.recall_schema import RECALL_DDL
from frostline.receiving_authorization_schema import RECEIVING_AUTHORIZATION_DDL
from frostline.report_subscriptions_schema import REPORT_SUBSCRIPTIONS_DDL
from frostline.retention_schema import RETENTION_DDL
from frostline.returns_schema import RETURNS_DDL
from frostline.risks_schema import RISKS_DDL
from frostline.scheduling_schema import SCHEDULING_DDL
from frostline.sensorhold_schema import SENSORHOLD_DDL
from frostline.servicedesk_schema import SERVICEDESK_DDL
from frostline.sessions_schema import SESSIONS_DDL
from frostline.shortfall_billing_schema import SHORTFALL_BILLING_DDL
from frostline.sitehold_schema import SITEHOLD_DDL
from frostline.sitehours_schema import SITEHOURS_DDL
from frostline.sites_schema import MIGRATION_3_SQL as SITES_DDL
from frostline.sla_schema import SLA_DDL
from frostline.supplierhold_schema import SUPPLIERHOLD_DDL
from frostline.tax_schema import TAX_DDL
from frostline.tempering_billing_schema import TEMPERING_BILLING_DDL
from frostline.tempering_schema import TEMPERING_DDL
from frostline.templates_schema import TEMPLATES_DDL
from frostline.training_schema import TRAINING_DDL
from frostline.transport_schema import TRANSPORT_DDL
from frostline.units_schema import UNITS_DDL
from frostline.vehiclehold_schema import VEHICLEHOLD_DDL
from frostline.views_schema import VIEWS_DDL
from frostline.visitors_schema import VISITORS_DDL
from frostline.waves_schema import WAVES_DDL
from frostline.webhooks_schema import WEBHOOKS_DDL
from frostline.yard_schema import YARD_DDL

MIGRATION_1 = """
CREATE TABLE chambers (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('chiller', 'freezer', 'blast', 'ambient')),
    temp_min_milli INTEGER NOT NULL,
    temp_max_milli INTEGER NOT NULL,
    target_milli INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'maintenance', 'decommissioned')),
    created_at TEXT NOT NULL,
    CHECK (temp_min_milli <= target_milli AND target_milli <= temp_max_milli)
);

CREATE TABLE sensors (
    id INTEGER PRIMARY KEY,
    chamber_id INTEGER NOT NULL REFERENCES chambers(id),
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    installed_at TEXT NOT NULL DEFAULT '',
    last_calibrated_at TEXT NOT NULL DEFAULT '',
    calibration_due_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'faulty', 'retired')),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_sensors_chamber ON sensors(chamber_id);

CREATE TABLE readings (
    id INTEGER PRIMARY KEY,
    sensor_id INTEGER NOT NULL REFERENCES sensors(id),
    recorded_at TEXT NOT NULL,
    temp_milli INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual'
        CHECK (source IN ('manual', 'import', 'probe'))
);
CREATE INDEX idx_readings_sensor_time ON readings(sensor_id, recorded_at);

CREATE TABLE excursions (
    id INTEGER PRIMARY KEY,
    chamber_id INTEGER NOT NULL REFERENCES chambers(id),
    sensor_id INTEGER NOT NULL REFERENCES sensors(id),
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL DEFAULT '',
    peak_milli INTEGER NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('above', 'below')),
    severity TEXT NOT NULL CHECK (severity IN ('minor', 'major', 'critical')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'acknowledged', 'resolved')),
    acknowledged_by TEXT NOT NULL DEFAULT '',
    acknowledged_at TEXT NOT NULL DEFAULT '',
    resolved_by TEXT NOT NULL DEFAULT '',
    resolution_note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_excursions_chamber ON excursions(chamber_id, status);

CREATE TABLE locations (
    id INTEGER PRIMARY KEY,
    chamber_id INTEGER NOT NULL REFERENCES chambers(id),
    code TEXT NOT NULL UNIQUE,
    aisle TEXT NOT NULL DEFAULT '',
    rack TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT '',
    position TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'pallet'
        CHECK (kind IN ('pallet', 'shelf', 'bulk', 'quarantine', 'dock')),
    capacity_units INTEGER NOT NULL DEFAULT 0 CHECK (capacity_units >= 0),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'blocked', 'decommissioned')),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_locations_chamber ON locations(chamber_id);

CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    billing_terms_days INTEGER NOT NULL DEFAULT 30 CHECK (billing_terms_days >= 0),
    credit_limit_cents INTEGER NOT NULL DEFAULT 0 CHECK (credit_limit_cents >= 0),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'suspended', 'closed')),
    created_at TEXT NOT NULL
);

CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT 'case',
    temp_class TEXT NOT NULL DEFAULT 'frozen'
        CHECK (temp_class IN ('frozen', 'chilled', 'ambient')),
    shelf_life_days INTEGER NOT NULL DEFAULT 0 CHECK (shelf_life_days >= 0),
    weight_grams INTEGER NOT NULL DEFAULT 0 CHECK (weight_grams >= 0),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'discontinued')),
    created_at TEXT NOT NULL,
    UNIQUE (customer_id, sku)
);
CREATE INDEX idx_products_customer ON products(customer_id);

CREATE TABLE lots (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    lot_code TEXT NOT NULL,
    expiry_date TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'available'
        CHECK (status IN ('available', 'quarantine', 'damaged', 'expired', 'depleted')),
    created_at TEXT NOT NULL,
    UNIQUE (product_id, lot_code)
);
CREATE INDEX idx_lots_product ON lots(product_id, expiry_date);

CREATE TABLE stock (
    id INTEGER PRIMARY KEY,
    lot_id INTEGER NOT NULL REFERENCES lots(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    qty_units INTEGER NOT NULL DEFAULT 0 CHECK (qty_units >= 0),
    reserved_units INTEGER NOT NULL DEFAULT 0 CHECK (reserved_units >= 0),
    updated_at TEXT NOT NULL,
    UNIQUE (lot_id, location_id),
    CHECK (reserved_units <= qty_units)
);
CREATE INDEX idx_stock_location ON stock(location_id);
CREATE INDEX idx_stock_lot ON stock(lot_id);

CREATE TABLE movements (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN (
        'receive', 'putaway', 'move', 'pick', 'ship', 'adjust',
        'damage', 'dispose', 'return', 'count')),
    lot_id INTEGER NOT NULL REFERENCES lots(id),
    from_location_id INTEGER REFERENCES locations(id),
    to_location_id INTEGER REFERENCES locations(id),
    qty_units INTEGER NOT NULL CHECK (qty_units != 0),
    reference TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT 'operator',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_movements_lot ON movements(lot_id, created_at);

CREATE TABLE receipts (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    reference TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'expected'
        CHECK (status IN ('expected', 'arrived', 'receiving', 'completed', 'cancelled')),
    expected_at TEXT NOT NULL DEFAULT '',
    arrived_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    dock_door TEXT NOT NULL DEFAULT '',
    carrier TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_receipts_customer ON receipts(customer_id, status);

CREATE TABLE receipt_lines (
    id INTEGER PRIMARY KEY,
    receipt_id INTEGER NOT NULL REFERENCES receipts(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    lot_code TEXT NOT NULL,
    expiry_date TEXT NOT NULL DEFAULT '',
    expected_qty INTEGER NOT NULL CHECK (expected_qty >= 0),
    received_qty INTEGER NOT NULL DEFAULT 0 CHECK (received_qty >= 0),
    damaged_qty INTEGER NOT NULL DEFAULT 0 CHECK (damaged_qty >= 0),
    location_id INTEGER REFERENCES locations(id)
);
CREATE INDEX idx_receipt_lines_receipt ON receipt_lines(receipt_id);

CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    reference TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'confirmed', 'picking', 'packed',
                          'shipped', 'delivered', 'cancelled')),
    requested_ship_at TEXT NOT NULL DEFAULT '',
    shipped_at TEXT NOT NULL DEFAULT '',
    carrier TEXT NOT NULL DEFAULT '',
    tracking TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_orders_customer ON orders(customer_id, status);

CREATE TABLE order_lines (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty_ordered INTEGER NOT NULL CHECK (qty_ordered > 0),
    qty_picked INTEGER NOT NULL DEFAULT 0 CHECK (qty_picked >= 0),
    qty_shipped INTEGER NOT NULL DEFAULT 0 CHECK (qty_shipped >= 0)
);
CREATE INDEX idx_order_lines_order ON order_lines(order_id);

CREATE TABLE allocations (
    id INTEGER PRIMARY KEY,
    order_line_id INTEGER NOT NULL REFERENCES order_lines(id),
    lot_id INTEGER NOT NULL REFERENCES lots(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    qty_units INTEGER NOT NULL CHECK (qty_units > 0),
    status TEXT NOT NULL DEFAULT 'reserved'
        CHECK (status IN ('reserved', 'picked', 'released', 'shipped')),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_allocations_line ON allocations(order_line_id, status);

CREATE TABLE counts (
    id INTEGER PRIMARY KEY,
    location_id INTEGER NOT NULL REFERENCES locations(id),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'completed', 'cancelled')),
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL DEFAULT '',
    counted_by TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE count_lines (
    id INTEGER PRIMARY KEY,
    count_id INTEGER NOT NULL REFERENCES counts(id),
    lot_id INTEGER NOT NULL REFERENCES lots(id),
    expected_qty INTEGER NOT NULL CHECK (expected_qty >= 0),
    counted_qty INTEGER CHECK (counted_qty IS NULL OR counted_qty >= 0),
    UNIQUE (count_id, lot_id)
);

CREATE TABLE damage_events (
    id INTEGER PRIMARY KEY,
    lot_id INTEGER NOT NULL REFERENCES lots(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    qty_units INTEGER NOT NULL CHECK (qty_units > 0),
    reason TEXT NOT NULL,
    disposition TEXT NOT NULL DEFAULT 'quarantine'
        CHECK (disposition IN ('quarantine', 'dispose', 'return')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'resolved')),
    reported_by TEXT NOT NULL DEFAULT 'operator',
    reported_at TEXT NOT NULL,
    resolved_at TEXT NOT NULL DEFAULT '',
    resolution_note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE rate_cards (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER REFERENCES customers(id),
    name TEXT NOT NULL,
    storage_cents_per_unit_day INTEGER NOT NULL DEFAULT 0
        CHECK (storage_cents_per_unit_day >= 0),
    receiving_cents_per_unit INTEGER NOT NULL DEFAULT 0
        CHECK (receiving_cents_per_unit >= 0),
    picking_cents_per_unit INTEGER NOT NULL DEFAULT 0
        CHECK (picking_cents_per_unit >= 0),
    shipping_cents_per_order INTEGER NOT NULL DEFAULT 0
        CHECK (shipping_cents_per_order >= 0),
    min_charge_cents INTEGER NOT NULL DEFAULT 0 CHECK (min_charge_cents >= 0),
    tax_rate_bps INTEGER NOT NULL DEFAULT 0 CHECK (tax_rate_bps >= 0),
    effective_from TEXT NOT NULL,
    effective_to TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE invoices (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    number TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'issued', 'paid', 'overdue', 'void')),
    period_start TEXT NOT NULL DEFAULT '',
    period_end TEXT NOT NULL DEFAULT '',
    issued_at TEXT NOT NULL DEFAULT '',
    due_at TEXT NOT NULL DEFAULT '',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    tax_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    paid_cents INTEGER NOT NULL DEFAULT 0 CHECK (paid_cents >= 0),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_invoices_customer ON invoices(customer_id, status);

CREATE TABLE invoice_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    kind TEXT NOT NULL CHECK (kind IN (
        'storage', 'receiving', 'picking', 'shipping', 'adjustment', 'minimum')),
    description TEXT NOT NULL,
    qty_units INTEGER NOT NULL DEFAULT 0,
    unit_cents INTEGER NOT NULL DEFAULT 0,
    amount_cents INTEGER NOT NULL
);
CREATE INDEX idx_invoice_lines_invoice ON invoice_lines(invoice_id);

CREATE TABLE payments (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    method TEXT NOT NULL DEFAULT 'bank'
        CHECK (method IN ('bank', 'card', 'cash', 'check', 'credit')),
    reference TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    entity TEXT NOT NULL,
    entity_id TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_audit_entity ON audit_log(entity, entity_id);
CREATE INDEX idx_audit_time ON audit_log(created_at);

CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

MIGRATION_2 = """
CREATE TABLE credit_notes (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    number TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'partially_applied', 'applied', 'refunded', 'void')),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    applied_cents INTEGER NOT NULL DEFAULT 0 CHECK (applied_cents >= 0),
    refunded_cents INTEGER NOT NULL DEFAULT 0 CHECK (refunded_cents >= 0),
    reason TEXT NOT NULL,
    issued_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (applied_cents + refunded_cents <= amount_cents)
);
CREATE INDEX idx_credit_notes_customer ON credit_notes(customer_id, status);
CREATE INDEX idx_credit_notes_invoice ON credit_notes(invoice_id);

CREATE TABLE credit_note_lines (
    id INTEGER PRIMARY KEY,
    credit_note_id INTEGER NOT NULL REFERENCES credit_notes(id),
    invoice_line_id INTEGER NOT NULL REFERENCES invoice_lines(id),
    description TEXT NOT NULL DEFAULT '',
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0)
);
CREATE INDEX idx_credit_note_lines_note ON credit_note_lines(credit_note_id);
CREATE INDEX idx_credit_note_lines_invoice_line ON credit_note_lines(invoice_line_id);

CREATE TABLE credit_applications (
    id INTEGER PRIMARY KEY,
    credit_note_id INTEGER NOT NULL REFERENCES credit_notes(id),
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    payment_id INTEGER REFERENCES payments(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    applied_at TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'operator'
);
CREATE INDEX idx_credit_applications_note ON credit_applications(credit_note_id);
CREATE INDEX idx_credit_applications_invoice ON credit_applications(invoice_id);

CREATE TABLE credit_refunds (
    id INTEGER PRIMARY KEY,
    credit_note_id INTEGER NOT NULL REFERENCES credit_notes(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    method TEXT NOT NULL DEFAULT 'bank'
        CHECK (method IN ('bank', 'card', 'cash', 'check')),
    reference TEXT NOT NULL DEFAULT '',
    refunded_at TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'operator'
);
CREATE INDEX idx_credit_refunds_note ON credit_refunds(credit_note_id);

CREATE TABLE dunning_notices (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    level TEXT NOT NULL CHECK (level IN ('reminder', 'warning', 'final')),
    invoice_numbers TEXT NOT NULL DEFAULT '',
    total_overdue_cents INTEGER NOT NULL DEFAULT 0 CHECK (total_overdue_cents >= 0),
    channel TEXT NOT NULL DEFAULT 'email',
    note TEXT NOT NULL DEFAULT '',
    sent_at TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'operator'
);
CREATE INDEX idx_dunning_customer ON dunning_notices(customer_id, sent_at);
"""

VOIDED_AT_DDL = """
-- When a void happened, so revenue and statements can reverse a
-- voided document in its void month instead of erasing it from
-- its issue month. Rows voided before this column existed keep
-- '' and take the date from their audit void line.
ALTER TABLE invoices ADD COLUMN voided_at TEXT NOT NULL DEFAULT '';
ALTER TABLE credit_notes ADD COLUMN voided_at TEXT NOT NULL DEFAULT '';
"""

# Position in this tuple is the migration version; append only.
_DDL: tuple[str, ...] = (
    MIGRATION_1,
    MIGRATION_2,
    QUALITY_DDL,
    SITES_DDL,
    MAINTENANCE_DDL,
    SLA_DDL,
    ENERGY_DDL,
    INDEXES_DDL,
    PALLETS_DDL,
    TEMPERING_DDL,
    RETURNS_DDL,
    LABOUR_DDL,
    DOCK_DDL,
    AUDIT_INDEXES_DDL,
    TEMPERING_BILLING_DDL,
    CLAIMS_DDL,
    WAVES_DDL,
    RECALL_DDL,
    CONTRACTS_DDL,
    DETENTION_BILLING_DDL,
    TAX_DDL,
    COUNT_POLICIES_DDL,
    PORTAL_DDL,
    EDI_DDL,
    YARD_DDL,
    CURRENCY_DDL,
    SHORTFALL_BILLING_DDL,
    MAPPING_DDL,
    PURCHASING_DDL,
    CROSSDOCK_DDL,
    ONBOARDING_DDL,
    TRANSPORT_DDL,
    INCIDENTS_DDL,
    ASSETS_DDL,
    SERVICEDESK_DDL,
    SCHEDULING_DDL,
    VISITORS_DDL,
    TRAINING_DDL,
    BUDGETS_DDL,
    PERMITS_DDL,
    DOCUMENTS_DDL,
    RISKS_DDL,
    PORTAL_TOKENS_DDL,
    BILLING_COMPLETENESS_DDL,
    WEBHOOKS_DDL,
    REPORT_SUBSCRIPTIONS_DDL,
    API_KEYS_DDL,
    RETENTION_DDL,
    FLAGS_DDL,
    SESSIONS_DDL,
    TEMPLATES_DDL,
    JOBS_DDL,
    CONTACTS_DDL,
    VIEWS_DDL,
    UNITS_DDL,
    HOLIDAYS_DDL,
    FXHISTORY_DDL,
    SITEHOURS_DDL,
    HOLIDAYPACK_DDL,
    BLACKOUT_DDL,
    DEFROST_DDL,
    CALIBREMIND_DDL,
    CHAMBERBUDGET_DDL,
    DOORMAINT_DDL,
    CREDITHOLD_DDL,
    QUARANTINE_DDL,
    SUPPLIERHOLD_DDL,
    CHAMBERHOLD_DDL,
    DOORHOLD_DDL,
    SENSORHOLD_DDL,
    CUSTOMERHOLD_DDL,
    LOCATIONHOLD_DDL,
    ASSETHOLD_DDL,
    VEHICLEHOLD_DDL,
    PALLETHOLD_DDL,
    CONTAINERHOLD_DDL,
    SITEHOLD_DDL,
    RECEIVING_AUTHORIZATION_DDL,
    OPERATOR_POLICY_DDL,
    VOIDED_AT_DDL,
)

MIGRATIONS: tuple[tuple[int, str], ...] = tuple(enumerate(_DDL, start=1))
SCHEMA_VERSION = len(_DDL)
