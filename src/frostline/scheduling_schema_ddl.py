"""DDL for the workforce scheduling tables.

Split from :mod:`frostline.scheduling_schema` (which keeps the
table list and the apply/present/require helpers, and re-exports
:data:`SCHEDULING_DDL`) so each module stays reviewable.
"""

from __future__ import annotations

# The decision columns a leave request and a swap request share:
# both start pending and record who decided, when, and why.
_DECISION_COLUMNS = """\
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected',
                          'cancelled')),
    reason TEXT NOT NULL DEFAULT '',
    decided_by TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL DEFAULT '',
    decision_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
"""

SCHEDULING_DDL = f"""
CREATE TABLE scheduling_patterns (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    cycle_days INTEGER NOT NULL CHECK (cycle_days BETWEEN 1 AND 56),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'retired')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    retired_at TEXT NOT NULL DEFAULT '',
    CHECK ((status = 'retired') = (retired_at <> ''))
);

CREATE TABLE scheduling_pattern_days (
    id INTEGER PRIMARY KEY,
    pattern_id INTEGER NOT NULL REFERENCES scheduling_patterns(id),
    day_index INTEGER NOT NULL CHECK (day_index >= 0),
    kind TEXT NOT NULL CHECK (kind IN ('work', 'rest')),
    start_minute INTEGER NOT NULL DEFAULT 0
        CHECK (start_minute BETWEEN 0 AND 1439),
    duration_minutes INTEGER NOT NULL DEFAULT 0
        CHECK (duration_minutes BETWEEN 0 AND 1440),
    break_minutes INTEGER NOT NULL DEFAULT 0
        CHECK (break_minutes >= 0),
    role TEXT NOT NULL DEFAULT '',
    UNIQUE (pattern_id, day_index),
    CHECK ((kind = 'rest') = (duration_minutes = 0)),
    CHECK (kind = 'work' OR (start_minute = 0 AND break_minutes = 0
                             AND role = '')),
    CHECK (break_minutes < duration_minutes OR duration_minutes = 0)
);

CREATE TABLE scheduling_assignments (
    id INTEGER PRIMARY KEY,
    worker_id INTEGER NOT NULL REFERENCES labour_workers(id),
    pattern_id INTEGER NOT NULL REFERENCES scheduling_patterns(id),
    starts_on TEXT NOT NULL,
    ends_on TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'ended')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    ended_at TEXT NOT NULL DEFAULT '',
    ended_reason TEXT NOT NULL DEFAULT '',
    CHECK (ends_on = '' OR ends_on >= starts_on),
    CHECK ((status = 'ended') = (ended_at <> ''))
);
CREATE INDEX idx_scheduling_assignments_worker
    ON scheduling_assignments(worker_id, status, starts_on);

CREATE TABLE scheduling_leave_requests (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    worker_id INTEGER NOT NULL REFERENCES labour_workers(id),
    kind TEXT NOT NULL
        CHECK (kind IN ('annual', 'sick', 'unpaid', 'other')),
    starts_on TEXT NOT NULL,
    ends_on TEXT NOT NULL,
    minutes INTEGER NOT NULL CHECK (minutes > 0),
{_DECISION_COLUMNS}    CHECK (ends_on >= starts_on),
    CHECK (status = 'pending' OR decided_at <> '')
);
CREATE INDEX idx_scheduling_leave_worker
    ON scheduling_leave_requests(worker_id, status, starts_on, ends_on);

CREATE TABLE scheduling_roster_entries (
    id INTEGER PRIMARY KEY,
    assignment_id INTEGER REFERENCES scheduling_assignments(id),
    worker_id INTEGER NOT NULL REFERENCES labour_workers(id),
    work_date TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    break_minutes INTEGER NOT NULL DEFAULT 0
        CHECK (break_minutes >= 0),
    role TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'scheduled'
        CHECK (status IN ('scheduled', 'leave', 'cancelled')),
    leave_request_id INTEGER
        REFERENCES scheduling_leave_requests(id),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    cancelled_at TEXT NOT NULL DEFAULT '',
    cancelled_reason TEXT NOT NULL DEFAULT '',
    CHECK (ends_at > starts_at),
    CHECK ((status = 'leave') = (leave_request_id IS NOT NULL)),
    CHECK ((status = 'cancelled') = (cancelled_at <> ''))
);
CREATE INDEX idx_scheduling_roster_worker_time
    ON scheduling_roster_entries(worker_id, starts_at, ends_at);
CREATE INDEX idx_scheduling_roster_date
    ON scheduling_roster_entries(work_date, status);
CREATE UNIQUE INDEX idx_scheduling_roster_assignment_date
    ON scheduling_roster_entries(assignment_id, work_date)
    WHERE assignment_id IS NOT NULL;

CREATE TABLE scheduling_swap_requests (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    entry_id INTEGER NOT NULL
        REFERENCES scheduling_roster_entries(id),
    other_entry_id INTEGER NOT NULL
        REFERENCES scheduling_roster_entries(id),
{_DECISION_COLUMNS}    CHECK (entry_id <> other_entry_id),
    CHECK (status = 'pending' OR decided_at <> '')
);
CREATE INDEX idx_scheduling_swaps_status
    ON scheduling_swap_requests(status, created_at, id);

CREATE TABLE scheduling_leave_policies (
    id INTEGER PRIMARY KEY,
    worker_id INTEGER NOT NULL REFERENCES labour_workers(id),
    kind TEXT NOT NULL
        CHECK (kind IN ('annual', 'sick', 'unpaid', 'other')),
    minutes_per_month INTEGER NOT NULL DEFAULT 0
        CHECK (minutes_per_month >= 0),
    cap_minutes INTEGER NOT NULL DEFAULT 0
        CHECK (cap_minutes >= 0),
    enforce_balance INTEGER NOT NULL DEFAULT 1
        CHECK (enforce_balance IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'inactive')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (worker_id, kind)
);

CREATE TABLE scheduling_leave_ledger (
    id INTEGER PRIMARY KEY,
    worker_id INTEGER NOT NULL REFERENCES labour_workers(id),
    kind TEXT NOT NULL
        CHECK (kind IN ('annual', 'sick', 'unpaid', 'other')),
    entry_kind TEXT NOT NULL
        CHECK (entry_kind IN ('accrual', 'usage', 'adjustment',
                              'reversal')),
    minutes INTEGER NOT NULL CHECK (minutes <> 0),
    period TEXT NOT NULL DEFAULT '',
    leave_request_id INTEGER
        REFERENCES scheduling_leave_requests(id),
    note TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (entry_kind <> 'accrual' OR minutes > 0),
    CHECK (entry_kind <> 'usage' OR minutes < 0),
    CHECK (period = '' OR entry_kind = 'accrual')
);
CREATE INDEX idx_scheduling_ledger_worker
    ON scheduling_leave_ledger(worker_id, kind, id);
CREATE UNIQUE INDEX idx_scheduling_ledger_accrual_period
    ON scheduling_leave_ledger(worker_id, kind, period)
    WHERE entry_kind = 'accrual' AND period <> '';

CREATE TABLE scheduling_coverage_requirements (
    id INTEGER PRIMARY KEY,
    role TEXT NOT NULL DEFAULT '',
    weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_minute INTEGER NOT NULL
        CHECK (start_minute BETWEEN 0 AND 1439),
    required_headcount INTEGER NOT NULL
        CHECK (required_headcount >= 0),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'inactive')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (role, weekday, start_minute)
);
"""
