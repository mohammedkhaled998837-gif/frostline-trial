"""Schema for customer onboarding cases and compliance documents.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`ONBOARDING_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.onboarding_schema import ONBOARDING_DDL

    MIGRATION_N = ONBOARDING_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_onboarding_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_onboarding_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any current database.

Model notes:

- A checklist *template* names the documents a class of customer must
  produce (trade licence, insurance, food-safety certificate, tax
  id, ...), which of them are required, and which carry an expiry
  date. Opening a *case* for a customer materialises one document
  row per template item, snapshotting kind/label/required/expiry, so
  editing or retiring a template never rewrites a case already in
  flight. Ad-hoc documents can be added to a case directly.
- A case walks ``draft -> in_review -> approved`` (or ``rejected``,
  which is terminal and frees the customer to open a fresh case).
  An approved case is the customer's standing compliance record: it
  can be ``suspended`` and reinstated, and it carries a periodic
  review date. The partial unique index enforces one live
  (non-rejected) case per customer.
- Documents walk ``pending -> received -> verified`` (or
  ``rejected``, which sends them back for a corrected copy, or
  ``waived`` with a recorded reason). Expiry is a date, not a
  status: an expired verified document stays verified on paper and
  the compliance reports flag it, which is what an auditor wants to
  see.
- Onboarding never touches order flow. The compliance report
  surfaces a ``blocked`` flag per customer for operators and other
  systems to act on; nothing here refuses an order.

Dates are stored as ISO ``YYYY-MM-DD``; timestamps as UTC ISO.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

# The checklist-item columns a template defines and a case's
# documents snapshot; one definition so the snapshot table can
# never drift from the template table it copies.
_ITEM_COLUMNS = """\
    item_code TEXT NOT NULL,
    label TEXT NOT NULL,
    kind TEXT NOT NULL
        CHECK (kind IN ('licence', 'insurance', 'food_safety',
                        'tax_id', 'other')),
    required INTEGER NOT NULL DEFAULT 1 CHECK (required IN (0, 1)),
    requires_expiry INTEGER NOT NULL DEFAULT 0
        CHECK (requires_expiry IN (0, 1)),
"""

ONBOARDING_DDL = f"""
CREATE TABLE onboarding_templates (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'retired')),
    review_interval_days INTEGER NOT NULL DEFAULT 365
        CHECK (review_interval_days BETWEEN 30 AND 1825),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    retired_at TEXT NOT NULL DEFAULT '',
    CHECK (status <> 'retired' OR retired_at <> '')
);

CREATE TABLE onboarding_template_items (
    id INTEGER PRIMARY KEY,
    template_id INTEGER NOT NULL REFERENCES onboarding_templates(id),
{_ITEM_COLUMNS}    UNIQUE (template_id, item_code)
);
CREATE INDEX idx_onboarding_items_template
    ON onboarding_template_items(template_id);

CREATE TABLE onboarding_cases (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    template_id INTEGER NOT NULL REFERENCES onboarding_templates(id),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'in_review', 'approved',
                          'rejected', 'suspended')),
    risk_rating TEXT NOT NULL DEFAULT ''
        CHECK (risk_rating IN ('', 'low', 'medium', 'high')),
    submitted_at TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL DEFAULT '',
    decision_reason TEXT NOT NULL DEFAULT '',
    approved_at TEXT NOT NULL DEFAULT '',
    next_review_at TEXT NOT NULL DEFAULT '',
    last_reviewed_at TEXT NOT NULL DEFAULT '',
    suspended_at TEXT NOT NULL DEFAULT '',
    suspension_reason TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (status NOT IN ('approved', 'suspended') OR approved_at <> ''),
    CHECK (status <> 'suspended' OR suspended_at <> ''),
    CHECK (status <> 'rejected' OR decided_at <> '')
);
CREATE UNIQUE INDEX idx_onboarding_cases_live_customer
    ON onboarding_cases(customer_id) WHERE status <> 'rejected';
CREATE INDEX idx_onboarding_cases_status
    ON onboarding_cases(status, next_review_at);
CREATE INDEX idx_onboarding_cases_customer
    ON onboarding_cases(customer_id, status);

CREATE TABLE onboarding_documents (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES onboarding_cases(id),
{_ITEM_COLUMNS}    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'received', 'verified',
                          'rejected', 'waived')),
    reference TEXT NOT NULL DEFAULT '',
    issued_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL DEFAULT '',
    verified_at TEXT NOT NULL DEFAULT '',
    verified_by TEXT NOT NULL DEFAULT '',
    rejection_reason TEXT NOT NULL DEFAULT '',
    waiver_reason TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (case_id, item_code),
    CHECK (expires_at = '' OR issued_at = '' OR expires_at >= issued_at),
    CHECK (status <> 'verified' OR verified_at <> ''),
    CHECK (status <> 'waived' OR waiver_reason <> '')
);
CREATE INDEX idx_onboarding_documents_case
    ON onboarding_documents(case_id, status);
CREATE INDEX idx_onboarding_documents_expiry
    ON onboarding_documents(expires_at) WHERE expires_at <> '';
"""

ONBOARDING_TABLES: tuple[str, ...] = (
    "onboarding_templates",
    "onboarding_template_items",
    "onboarding_cases",
    "onboarding_documents",
)


apply_onboarding_schema, onboarding_present, require_onboarding_schema = schema_functions(
    name="onboarding",
    label="onboarding",
    table_label="onboarding",
    tables=ONBOARDING_TABLES,
    ddl=ONBOARDING_DDL,
    missing=(
        "onboarding tables are missing from this database; "
        "upgrade Frostline so the onboarding migration runs"
    ),
    plural=True,
)
