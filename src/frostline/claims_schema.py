"""Schema for spoilage insurance policies and claims.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`CLAIMS_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.claims_schema import CLAIMS_DDL

    MIGRATION_N = CLAIMS_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_claims_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_claims_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Four new tables. A policy covers one cause family (a temperature
excursion, equipment failure, power loss, or other spoilage) over a
validity window, with an exact-cent deductible and an aggregate
limit: approvals across the whole policy may never exceed the limit.
A claim snapshots the policy deductible at filing time so a later
policy edit never reprices a claim already in flight. Claim lines
link the damage events and lots whose value is being claimed, with a
declared exact-cent value per unit; evidence rows carry excursion
and nonconformance references as data, because an insurer's file
often cites records by the numbers printed on them. Nothing existing
is altered, so the script is safe on any database that already has
``damage_events`` and ``lots``.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

CLAIMS_DDL = """
CREATE TABLE insurance_policies (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    insurer TEXT NOT NULL,
    coverage_kind TEXT NOT NULL
        CHECK (coverage_kind IN ('excursion', 'equipment', 'power', 'other')),
    deductible_cents INTEGER NOT NULL DEFAULT 0
        CHECK (deductible_cents >= 0),
    limit_cents INTEGER NOT NULL CHECK (limit_cents > 0),
    valid_from TEXT NOT NULL,
    valid_to TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'cancelled')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    cancelled_at TEXT NOT NULL DEFAULT '',
    CHECK (valid_to >= valid_from),
    CHECK (deductible_cents <= limit_cents),
    CHECK (status <> 'cancelled' OR cancelled_at <> '')
);

CREATE TABLE insurance_claims (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    policy_id INTEGER NOT NULL REFERENCES insurance_policies(id),
    cause TEXT NOT NULL
        CHECK (cause IN ('excursion', 'equipment', 'power', 'other')),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'submitted', 'under_review', 'approved',
                          'partially_approved', 'denied', 'paid', 'closed')),
    incident_start_at TEXT NOT NULL,
    incident_end_at TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    deductible_cents INTEGER NOT NULL DEFAULT 0
        CHECK (deductible_cents >= 0),
    approved_cents INTEGER NOT NULL DEFAULT 0 CHECK (approved_cents >= 0),
    payout_cents INTEGER NOT NULL DEFAULT 0 CHECK (payout_cents >= 0),
    payout_date TEXT NOT NULL DEFAULT '',
    payout_reference TEXT NOT NULL DEFAULT '',
    decision_note TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'operator',
    submitted_at TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL DEFAULT '',
    paid_at TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (incident_end_at >= incident_start_at),
    CHECK (payout_cents <= approved_cents),
    CHECK (status NOT IN ('submitted', 'under_review', 'approved',
                          'partially_approved', 'denied', 'paid', 'closed')
           OR submitted_at <> ''),
    CHECK (status NOT IN ('approved', 'partially_approved', 'denied',
                          'paid', 'closed') OR decided_at <> ''),
    CHECK (status NOT IN ('approved', 'partially_approved', 'paid', 'closed')
           OR approved_cents > 0),
    CHECK (status NOT IN ('paid', 'closed')
           OR (paid_at <> '' AND payout_cents = approved_cents)),
    CHECK (status <> 'closed' OR closed_at <> '')
);
CREATE INDEX idx_insurance_claims_policy
    ON insurance_claims(policy_id, status);
CREATE INDEX idx_insurance_claims_status
    ON insurance_claims(status, incident_start_at);

CREATE TABLE insurance_claim_lines (
    id INTEGER PRIMARY KEY,
    claim_id INTEGER NOT NULL REFERENCES insurance_claims(id),
    damage_event_id INTEGER REFERENCES damage_events(id),
    lot_id INTEGER REFERENCES lots(id),
    qty_units INTEGER NOT NULL CHECK (qty_units > 0),
    unit_value_cents INTEGER NOT NULL CHECK (unit_value_cents >= 0),
    note TEXT NOT NULL DEFAULT '',
    CHECK (damage_event_id IS NOT NULL OR lot_id IS NOT NULL)
);
CREATE INDEX idx_insurance_claim_lines_claim
    ON insurance_claim_lines(claim_id);
CREATE INDEX idx_insurance_claim_lines_damage
    ON insurance_claim_lines(damage_event_id);
CREATE INDEX idx_insurance_claim_lines_lot
    ON insurance_claim_lines(lot_id);

CREATE TABLE insurance_claim_evidence (
    id INTEGER PRIMARY KEY,
    claim_id INTEGER NOT NULL REFERENCES insurance_claims(id),
    kind TEXT NOT NULL CHECK (kind IN ('excursion', 'ncr', 'other')),
    reference TEXT NOT NULL,
    excursion_id INTEGER REFERENCES excursions(id),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (claim_id, kind, reference)
);
CREATE INDEX idx_insurance_claim_evidence_claim
    ON insurance_claim_evidence(claim_id);
"""

CLAIMS_TABLES: tuple[str, ...] = (
    "insurance_policies",
    "insurance_claims",
    "insurance_claim_lines",
    "insurance_claim_evidence",
)


apply_claims_schema, claims_present, require_claims_schema = schema_functions(
    name="claims",
    label="claims",
    table_label="claims",
    tables=CLAIMS_TABLES,
    ddl=CLAIMS_DDL,
    missing=(
        "claims tables are missing from this database; "
        "upgrade Frostline so the claims migration runs"
    ),
    plural=True,
)
