"""Schema for the risk register and risk assessments.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`RISKS_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.risks_schema import RISKS_DDL

    _DDL = (..., RISKS_DDL)

Until that lands, :func:`apply_risks_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_risks_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any database that already has
``sites`` and ``chambers``.

Model notes:

- A risk is a standing threat to the operation, scored on the usual
  5x5 matrix: likelihood 1-5 times impact 1-5. The *inherent* score
  is the exposure before controls; the *residual* score is what
  remains once the controls in place are credited. Residual fields
  stay NULL until the first assessment, so an unassessed risk is
  visibly different from one assessed down to a low score. Scores
  are stored next to their factors, with CHECKs keeping the three
  in agreement, because reports sort and band by score constantly.
- Controls are individual records (preventive, detective, or
  corrective), each with an effectiveness judgement, rather than a
  paragraph of text: retiring a control or finding one ineffective
  is exactly what a review needs to see.
- Treatment actions are the commitments that move a risk from its
  residual score toward a target: owner, due date, and optionally
  the likelihood/impact the action is meant to achieve.
- Every assessment and periodic review appends a row to
  ``risk_reviews`` with the residual factors judged that day, so the
  register shows whether exposure is actually falling over time
  instead of only ever showing today's opinion.

Timestamps are stored UTC ISO strings, empty string meaning "has
not happened yet"; identified/review/due dates are plain
``YYYY-MM-DD`` dates.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

RISKS_DDL = """
CREATE TABLE risks (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL
        CHECK (category IN ('temperature', 'equipment', 'safety',
                            'quality', 'security', 'operational',
                            'compliance', 'environmental', 'financial',
                            'people')),
    status TEXT NOT NULL DEFAULT 'identified'
        CHECK (status IN ('identified', 'assessed', 'treating',
                          'monitoring', 'accepted', 'closed')),
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    cause TEXT NOT NULL DEFAULT '',
    consequence TEXT NOT NULL DEFAULT '',
    site_id INTEGER REFERENCES sites(id),
    chamber_id INTEGER REFERENCES chambers(id),
    owner TEXT NOT NULL,
    identified_by TEXT NOT NULL DEFAULT '',
    identified_on TEXT NOT NULL,
    inherent_likelihood INTEGER NOT NULL
        CHECK (inherent_likelihood BETWEEN 1 AND 5),
    inherent_impact INTEGER NOT NULL
        CHECK (inherent_impact BETWEEN 1 AND 5),
    inherent_score INTEGER NOT NULL
        CHECK (inherent_score BETWEEN 1 AND 25),
    residual_likelihood INTEGER
        CHECK (residual_likelihood IS NULL
               OR residual_likelihood BETWEEN 1 AND 5),
    residual_impact INTEGER
        CHECK (residual_impact IS NULL OR residual_impact BETWEEN 1 AND 5),
    residual_score INTEGER
        CHECK (residual_score IS NULL OR residual_score BETWEEN 1 AND 25),
    review_interval_days INTEGER NOT NULL DEFAULT 90
        CHECK (review_interval_days BETWEEN 1 AND 1825),
    last_reviewed_on TEXT NOT NULL DEFAULT '',
    next_review_date TEXT NOT NULL,
    accepted_by TEXT NOT NULL DEFAULT '',
    accepted_at TEXT NOT NULL DEFAULT '',
    acceptance_note TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL DEFAULT '',
    closure_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (inherent_score = inherent_likelihood * inherent_impact),
    CHECK ((residual_likelihood IS NULL) = (residual_impact IS NULL)),
    CHECK ((residual_likelihood IS NULL) = (residual_score IS NULL)),
    CHECK (residual_score IS NULL
           OR residual_score = residual_likelihood * residual_impact),
    CHECK (status <> 'accepted' OR accepted_at <> ''),
    CHECK (status <> 'accepted' OR residual_score IS NOT NULL),
    CHECK (status <> 'closed' OR closed_at <> '')
);
CREATE INDEX idx_risks_status_score
    ON risks(status, residual_score, inherent_score);
CREATE INDEX idx_risks_category ON risks(category, status);
CREATE INDEX idx_risks_owner ON risks(owner, status);
CREATE INDEX idx_risks_next_review ON risks(status, next_review_date);
CREATE INDEX idx_risks_site ON risks(site_id);
CREATE INDEX idx_risks_chamber ON risks(chamber_id);

CREATE TABLE risk_controls (
    id INTEGER PRIMARY KEY,
    risk_id INTEGER NOT NULL REFERENCES risks(id),
    description TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'preventive'
        CHECK (kind IN ('preventive', 'detective', 'corrective')),
    effectiveness TEXT NOT NULL DEFAULT 'untested'
        CHECK (effectiveness IN ('effective', 'partial',
                                 'ineffective', 'untested')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'planned', 'retired')),
    owner TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_risk_controls_risk ON risk_controls(risk_id, status);

CREATE TABLE risk_actions (
    id INTEGER PRIMARY KEY,
    risk_id INTEGER NOT NULL REFERENCES risks(id),
    description TEXT NOT NULL,
    owner TEXT NOT NULL,
    due_date TEXT NOT NULL,
    target_likelihood INTEGER
        CHECK (target_likelihood IS NULL
               OR target_likelihood BETWEEN 1 AND 5),
    target_impact INTEGER
        CHECK (target_impact IS NULL OR target_impact BETWEEN 1 AND 5),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'in_progress', 'completed', 'cancelled')),
    completed_at TEXT NOT NULL DEFAULT '',
    completion_note TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK ((target_likelihood IS NULL) = (target_impact IS NULL)),
    CHECK (status <> 'completed' OR completed_at <> ''),
    CHECK (status <> 'cancelled' OR cancel_reason <> '')
);
CREATE INDEX idx_risk_actions_risk ON risk_actions(risk_id, status);
CREATE INDEX idx_risk_actions_due ON risk_actions(status, due_date);

CREATE TABLE risk_reviews (
    id INTEGER PRIMARY KEY,
    risk_id INTEGER NOT NULL REFERENCES risks(id),
    kind TEXT NOT NULL
        CHECK (kind IN ('assessment', 'review')),
    likelihood INTEGER NOT NULL CHECK (likelihood BETWEEN 1 AND 5),
    impact INTEGER NOT NULL CHECK (impact BETWEEN 1 AND 5),
    score INTEGER NOT NULL CHECK (score BETWEEN 1 AND 25),
    reviewer TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    reviewed_on TEXT NOT NULL,
    next_review_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (score = likelihood * impact)
);
CREATE INDEX idx_risk_reviews_risk ON risk_reviews(risk_id, reviewed_on, id);
"""

RISKS_TABLES: tuple[str, ...] = (
    "risks",
    "risk_controls",
    "risk_actions",
    "risk_reviews",
)


apply_risks_schema, risks_present, require_risks_schema = schema_functions(
    name="risks",
    label="risks",
    table_label="risk",
    tables=RISKS_TABLES,
    ddl=RISKS_DDL,
    missing=(
        "risk tables are missing from this database; upgrade Frostline so the risks migration runs"
    ),
    plural=True,
)
