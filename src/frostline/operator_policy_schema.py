"""Operator-stated grading thresholds and placement kinds.

Excursion severity used to be graded by built-in 2C/5C/4h limits and
product placement by a built-in temperature-class table; neither has
a source in law or a standard. This migration stores the operator's
own choices instead: per-chamber severity thresholds (all three or
none; none means excursions stay ``ungraded`` rather than silently
graded) and per-product allowed chamber kinds (NULL means not yet
stated, and putaway is refused naming the choice). Existing chambers,
products, and excursions keep every stored value; the excursions
table is rebuilt only to admit the honest ``ungraded`` severity.
"""

from __future__ import annotations

OPERATOR_POLICY_DDL = """
ALTER TABLE chambers ADD COLUMN severity_minor_limit_milli INTEGER
    CHECK (severity_minor_limit_milli IS NULL OR severity_minor_limit_milli > 0);
ALTER TABLE chambers ADD COLUMN severity_major_limit_milli INTEGER
    CHECK (severity_major_limit_milli IS NULL OR severity_major_limit_milli > 0);
ALTER TABLE chambers ADD COLUMN severity_sustained_minutes INTEGER
    CHECK (severity_sustained_minutes IS NULL OR severity_sustained_minutes > 0);
ALTER TABLE products ADD COLUMN allowed_chamber_kinds TEXT
    CHECK (allowed_chamber_kinds IS NULL OR length(allowed_chamber_kinds) > 0);
PRAGMA foreign_keys = OFF;
BEGIN;
CREATE TABLE excursions_new (
    id INTEGER PRIMARY KEY,
    chamber_id INTEGER NOT NULL REFERENCES chambers(id),
    sensor_id INTEGER NOT NULL REFERENCES sensors(id),
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL DEFAULT '',
    peak_milli INTEGER NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('above', 'below')),
    severity TEXT NOT NULL
        CHECK (severity IN ('minor', 'major', 'critical', 'ungraded')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'acknowledged', 'resolved')),
    acknowledged_by TEXT NOT NULL DEFAULT '',
    acknowledged_at TEXT NOT NULL DEFAULT '',
    resolved_by TEXT NOT NULL DEFAULT '',
    resolution_note TEXT NOT NULL DEFAULT ''
);
INSERT INTO excursions_new
    (id, chamber_id, sensor_id, started_at, ended_at, peak_milli,
     direction, severity, status, acknowledged_by, acknowledged_at,
     resolved_by, resolution_note)
SELECT id, chamber_id, sensor_id, started_at, ended_at, peak_milli,
       direction, severity, status, acknowledged_by, acknowledged_at,
       resolved_by, resolution_note
FROM excursions;
DROP TABLE excursions;
ALTER TABLE excursions_new RENAME TO excursions;
CREATE INDEX idx_excursions_chamber ON excursions(chamber_id, status);
CREATE INDEX idx_excursions_status_severity ON excursions(status, severity);
COMMIT;
PRAGMA foreign_keys = ON;
"""

__all__ = ["OPERATOR_POLICY_DDL"]
