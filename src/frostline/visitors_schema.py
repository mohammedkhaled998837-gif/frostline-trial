"""Schema for visitor and contractor management.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`VISITORS_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.visitors_schema import VISITORS_DDL

    MIGRATION_N = VISITORS_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_visitors_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_visitors_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any database that already has
``sites``.

Model notes:

- A company is an outside organisation whose people come on site:
  a contractor doing work, a supplier delivering or servicing, or
  another visitor's employer. Companies start ``pending`` and must
  be ``approved`` before their people can check in; ``suspended``
  stops new check-ins without erasing history. Contractors also
  need insurance on file and unexpired on the day of the visit --
  that gate is enforced at check-in, not at registration, so a
  renewal recorded late still lets the crew in.
- A visit is one person expected at one site: pre-registered with
  a host and a purpose, checked in against a numbered badge once
  the site induction is acknowledged, and checked out when they
  leave. ``expected_until`` is the planned departure; the overstay
  report is simply checked-in visits past it. Cancelled and
  no-show visits stay on record, because the gate log is evidence.
- A badge number can be held by only one checked-in visit at a
  time (partial unique index). The number stays on the visit after
  check-out for history, and is free for the next visitor.

Timestamps are stored UTC ISO strings, empty string meaning "has
not happened yet"; insurance expiry is a calendar date.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

VISITORS_DDL = """
CREATE TABLE visitor_companies (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'contractor'
        CHECK (kind IN ('contractor', 'supplier', 'other')),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'suspended')),
    insurance_expiry TEXT NOT NULL DEFAULT '',
    insurance_reference TEXT NOT NULL DEFAULT '',
    contact_name TEXT NOT NULL DEFAULT '',
    contact_email TEXT NOT NULL DEFAULT '',
    contact_phone TEXT NOT NULL DEFAULT '',
    approved_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (status <> 'approved' OR approved_at <> '')
);
CREATE INDEX idx_visitor_companies_status
    ON visitor_companies(status, kind);

CREATE TABLE visits (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    visitor_name TEXT NOT NULL,
    company_id INTEGER REFERENCES visitor_companies(id),
    site_id INTEGER REFERENCES sites(id),
    host TEXT NOT NULL,
    purpose TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'expected'
        CHECK (status IN ('expected', 'checked_in', 'checked_out',
                          'cancelled', 'no_show')),
    expected_from TEXT NOT NULL,
    expected_until TEXT NOT NULL,
    checked_in_at TEXT NOT NULL DEFAULT '',
    checked_out_at TEXT NOT NULL DEFAULT '',
    badge_number TEXT NOT NULL DEFAULT '',
    induction_ack_at TEXT NOT NULL DEFAULT '',
    escort_required INTEGER NOT NULL DEFAULT 0
        CHECK (escort_required IN (0, 1)),
    vehicle_plate TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (expected_until > expected_from),
    CHECK (status <> 'checked_in' OR checked_in_at <> ''),
    CHECK (status <> 'checked_in' OR badge_number <> ''),
    CHECK (status <> 'checked_in' OR induction_ack_at <> ''),
    CHECK (status <> 'checked_out' OR checked_out_at <> '')
);
CREATE UNIQUE INDEX idx_visits_badge_on_site
    ON visits(badge_number)
    WHERE status = 'checked_in' AND badge_number <> '';
CREATE INDEX idx_visits_status_expected
    ON visits(status, expected_from);
CREATE INDEX idx_visits_company
    ON visits(company_id, status);
CREATE INDEX idx_visits_site_status
    ON visits(site_id, status);
"""

VISITORS_TABLES: tuple[str, ...] = (
    "visitor_companies",
    "visits",
)


apply_visitors_schema, visitors_present, require_visitors_schema = schema_functions(
    name="visitors",
    label="visitors",
    table_label="visitor",
    tables=VISITORS_TABLES,
    ddl=VISITORS_DDL,
    missing=(
        "visitor tables are missing from this database; "
        "upgrade Frostline so the visitors migration runs"
    ),
    plural=True,
)
