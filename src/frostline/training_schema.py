"""Schema for training courses, sessions, and competency records.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`TRAINING_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.training_schema import TRAINING_DDL

    MIGRATION_N = TRAINING_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_training_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_training_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any database that already has
``labour_workers``.

Model notes:

- A course is the unit of competency: a code operators recognise
  (``FLT-REFRESHER``), a category, how long a pass stays valid
  (``validity_months``, zero meaning it never expires), how long
  the training takes, and whether passing an assessment is required
  or attendance alone is enough.
- ``training_course_roles`` names the worker roles a course is
  mandatory for. A course with no roles is optional training: it
  can still be scheduled and recorded, but it never appears in the
  compliance matrix. Roles are stored lower-cased and matched
  against the worker's labour role case-insensitively.
- A session is one scheduled run of a course with a trainer and a
  seat capacity. Enrolments carry attendance and the assessment
  result; completing a session is what turns attended passes into
  competency records, so a half-marked register can never quietly
  certify anyone.
- Competency records are history, not a single overwritten row: a
  renewal adds a new record and the latest achievement per worker
  and course is the one that counts. ``source`` distinguishes a
  pass earned in a session here from an external certificate
  recorded by hand.

Dates are plain ``YYYY-MM-DD``; timestamps are UTC ISO strings,
empty string meaning "has not happened yet".
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

TRAINING_DDL = """
CREATE TABLE training_courses (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other'
        CHECK (category IN ('safety', 'equipment', 'food_safety',
                            'quality', 'compliance', 'other')),
    validity_months INTEGER NOT NULL DEFAULT 12
        CHECK (validity_months BETWEEN 0 AND 120),
    duration_minutes INTEGER NOT NULL DEFAULT 60
        CHECK (duration_minutes BETWEEN 1 AND 10080),
    assessment_required INTEGER NOT NULL DEFAULT 1
        CHECK (assessment_required IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'retired')),
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE training_course_roles (
    course_id INTEGER NOT NULL REFERENCES training_courses(id),
    role TEXT NOT NULL,
    PRIMARY KEY (course_id, role)
);
CREATE INDEX idx_training_course_roles_role
    ON training_course_roles(role, course_id);

CREATE TABLE training_sessions (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    course_id INTEGER NOT NULL REFERENCES training_courses(id),
    scheduled_on TEXT NOT NULL,
    trainer TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    capacity INTEGER NOT NULL CHECK (capacity BETWEEN 1 AND 1000),
    status TEXT NOT NULL DEFAULT 'scheduled'
        CHECK (status IN ('scheduled', 'completed', 'cancelled')),
    completed_on TEXT NOT NULL DEFAULT '',
    cancelled_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (status <> 'completed' OR completed_on <> ''),
    CHECK (status <> 'cancelled' OR cancelled_reason <> '')
);
CREATE INDEX idx_training_sessions_course
    ON training_sessions(course_id, scheduled_on);
CREATE INDEX idx_training_sessions_status_date
    ON training_sessions(status, scheduled_on);

CREATE TABLE training_enrolments (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES training_sessions(id),
    worker_id INTEGER NOT NULL REFERENCES labour_workers(id),
    status TEXT NOT NULL DEFAULT 'enrolled'
        CHECK (status IN ('enrolled', 'attended', 'absent', 'cancelled')),
    assessment TEXT NOT NULL DEFAULT ''
        CHECK (assessment IN ('', 'pass', 'fail')),
    score_percent INTEGER
        CHECK (score_percent IS NULL OR score_percent BETWEEN 0 AND 100),
    enrolled_at TEXT NOT NULL,
    marked_at TEXT NOT NULL DEFAULT '',
    UNIQUE (session_id, worker_id),
    CHECK (assessment = '' OR status = 'attended'),
    CHECK (score_percent IS NULL OR status = 'attended')
);
CREATE INDEX idx_training_enrolments_worker
    ON training_enrolments(worker_id, status);
CREATE INDEX idx_training_enrolments_session
    ON training_enrolments(session_id, status);

CREATE TABLE training_competencies (
    id INTEGER PRIMARY KEY,
    worker_id INTEGER NOT NULL REFERENCES labour_workers(id),
    course_id INTEGER NOT NULL REFERENCES training_courses(id),
    achieved_on TEXT NOT NULL,
    expires_on TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual'
        CHECK (source IN ('session', 'manual')),
    session_id INTEGER REFERENCES training_sessions(id),
    certificate_ref TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    recorded_at TEXT NOT NULL,
    UNIQUE (worker_id, course_id, achieved_on),
    CHECK (source <> 'session' OR session_id IS NOT NULL),
    CHECK (expires_on = '' OR expires_on > achieved_on)
);
CREATE INDEX idx_training_competencies_worker_course
    ON training_competencies(worker_id, course_id, achieved_on);
CREATE INDEX idx_training_competencies_expiry
    ON training_competencies(expires_on);
"""

TRAINING_TABLES: tuple[str, ...] = (
    "training_courses",
    "training_course_roles",
    "training_sessions",
    "training_enrolments",
    "training_competencies",
)


apply_training_schema, training_present, require_training_schema = schema_functions(
    name="training",
    label="training",
    table_label="training",
    tables=TRAINING_TABLES,
    ddl=TRAINING_DDL,
    missing=(
        "training tables are missing from this database; "
        "upgrade Frostline so the training migration runs"
    ),
    plural=True,
)
