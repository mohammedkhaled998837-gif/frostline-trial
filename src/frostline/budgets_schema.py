"""Schema for cost centres, annual budgets, actuals, and revisions.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`BUDGETS_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.budgets_schema import BUDGETS_DDL

    MIGRATION_N = BUDGETS_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_budgets_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_budgets_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any database that already has
``sites``.

Model notes:

- A cost centre is a bucket spend is planned and reported against:
  a chamber hall, the transport desk, head office. It has a code, a
  kind, an optional site, and a manager name. Closing a centre
  stops new budget lines and actuals naming it; history stays.
- One budget per calendar year. Lines are monthly amounts in exact
  cents per cost centre and category (``ENERGY``, ``LABOUR``, ...;
  categories are operator codes, not a fixed list, because every
  warehouse slices spend differently). A missing line is a zero
  plan, not an error: actuals can land where nothing was budgeted,
  and the variance report says so.
- The workflow is ``draft -> approved -> locked``. Draft lines are
  edited freely and no actuals post against a draft. Approval
  freezes the plan except through revisions: every later line
  change needs a reason and lands in the revision ledger with the
  old and new amounts, so the approved plan can always be
  reconstructed. Locking closes the year: no line changes and no
  further actuals, and it is terminal.
- Actuals are an append-only ledger of postings (manual entries and
  imported rows). Amounts are signed cents: a supplier credit is a
  negative posting, never an edit of the original. A non-empty
  ``reference`` (an invoice number, a payroll run id) is unique per
  budget year, which is what makes re-importing the same file a
  counted skip instead of a double posting.
- The revision ledger also records approval and locking, so one
  ordered list tells the whole story of a budget year.

Money is integer cents throughout; months are 1-12 within the year.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

BUDGETS_DDL = """
CREATE TABLE cost_centres (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'operations'
        CHECK (kind IN ('operations', 'warehouse', 'transport',
                        'maintenance', 'admin', 'sales', 'other')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'closed')),
    site_id INTEGER REFERENCES sites(id),
    manager TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_cost_centres_status_kind ON cost_centres(status, kind);
CREATE INDEX idx_cost_centres_site ON cost_centres(site_id);

CREATE TABLE budgets (
    id INTEGER PRIMARY KEY,
    year INTEGER NOT NULL UNIQUE CHECK (year BETWEEN 2000 AND 2100),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'approved', 'locked')),
    approved_at TEXT NOT NULL DEFAULT '',
    approved_by TEXT NOT NULL DEFAULT '',
    locked_at TEXT NOT NULL DEFAULT '',
    locked_by TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (status = 'draft' OR approved_at <> ''),
    CHECK (status <> 'locked' OR locked_at <> ''),
    CHECK (status <> 'draft' OR locked_at = '')
);

CREATE TABLE budget_lines (
    id INTEGER PRIMARY KEY,
    budget_id INTEGER NOT NULL REFERENCES budgets(id),
    cost_centre_id INTEGER NOT NULL REFERENCES cost_centres(id),
    category TEXT NOT NULL,
    month INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (budget_id, cost_centre_id, category, month)
);
CREATE INDEX idx_budget_lines_budget
    ON budget_lines(budget_id, cost_centre_id, category, month);

CREATE TABLE budget_actuals (
    id INTEGER PRIMARY KEY,
    budget_id INTEGER NOT NULL REFERENCES budgets(id),
    cost_centre_id INTEGER NOT NULL REFERENCES cost_centres(id),
    category TEXT NOT NULL,
    month INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    amount_cents INTEGER NOT NULL CHECK (amount_cents <> 0),
    source TEXT NOT NULL DEFAULT 'manual'
        CHECK (source IN ('manual', 'import')),
    reference TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_budget_actuals_budget
    ON budget_actuals(budget_id, cost_centre_id, category, month);
CREATE UNIQUE INDEX idx_budget_actuals_reference
    ON budget_actuals(budget_id, reference) WHERE reference <> '';

CREATE TABLE budget_revisions (
    id INTEGER PRIMARY KEY,
    budget_id INTEGER NOT NULL REFERENCES budgets(id),
    revision_no INTEGER NOT NULL CHECK (revision_no >= 1),
    kind TEXT NOT NULL
        CHECK (kind IN ('line_set', 'line_removed', 'approved', 'locked')),
    cost_centre_code TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    month INTEGER NOT NULL DEFAULT 0 CHECK (month BETWEEN 0 AND 12),
    old_amount_cents INTEGER,
    new_amount_cents INTEGER,
    reason TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (budget_id, revision_no)
);
CREATE INDEX idx_budget_revisions_budget
    ON budget_revisions(budget_id, revision_no);
"""

BUDGETS_TABLES: tuple[str, ...] = (
    "cost_centres",
    "budgets",
    "budget_lines",
    "budget_actuals",
    "budget_revisions",
)


apply_budgets_schema, budgets_present, require_budgets_schema = schema_functions(
    name="budgets",
    label="budget",
    table_label="budget",
    tables=BUDGETS_TABLES,
    ddl=BUDGETS_DDL,
    missing=(
        "budget tables are missing from this database; "
        "upgrade Frostline so the budget migration runs"
    ),
    plural=True,
)
