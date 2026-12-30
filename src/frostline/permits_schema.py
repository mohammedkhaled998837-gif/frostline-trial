"""Schema for permits to work.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`PERMITS_DDL` to the ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.permits_schema import PERMITS_DDL

    _DDL = (..., PERMITS_DDL)

Until that lands, :func:`apply_permits_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_permits_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is
altered, so the script is safe on any database that already has
``sites`` and ``chambers``.

Model notes:

- A permit authorises one piece of hazardous work -- hot work,
  confined-space entry, electrical work, working at height, cold
  room entry -- at one place for one validity window. The issuer
  owns the hazard assessment; the acceptor is the person who will
  do or supervise the work and who signs the handback. They must
  be different people: nobody issues a permit to themselves.
- The lifecycle is ``draft -> issued -> active`` (the acceptor
  accepting starts the work), ``active`` may be ``suspended`` and
  resumed, and the permit ends ``closed`` with a handback note or
  ``cancelled`` before work starts. Expiry is not a stored status:
  an issued or active permit past ``valid_until`` is expired by
  derivation, so the board and the alerts judge it against the
  clock instead of trusting a status somebody forgot to flip.
- Hazards, controls, and isolation points are child rows, not
  free text, because the gates judge them one by one: issue needs
  hazards named and every control confirmed; acceptance needs
  every isolation applied; handback needs every isolation
  restored. A permit with no isolation points is legitimate
  (working at height may isolate nothing) -- the gate is over the
  points that exist.
- ``permit_events`` is the append-only timeline (issued, accepted,
  suspended, resumed, extended, closed, cancelled), so a permit
  suspended twice keeps both suspensions on record.

Timestamps are stored UTC ISO strings, empty string meaning "has
not happened yet".
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

PERMITS_DDL = """
CREATE TABLE permits (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    permit_type TEXT NOT NULL
        CHECK (permit_type IN ('hot_work', 'confined_space', 'electrical',
                               'working_at_height', 'cold_room_entry', 'other')),
    site_id INTEGER REFERENCES sites(id),
    chamber_id INTEGER REFERENCES chambers(id),
    location_detail TEXT NOT NULL DEFAULT '',
    work_description TEXT NOT NULL,
    issuer TEXT NOT NULL,
    acceptor TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'issued', 'active', 'suspended',
                          'closed', 'cancelled')),
    valid_from TEXT NOT NULL,
    valid_until TEXT NOT NULL,
    issued_at TEXT NOT NULL DEFAULT '',
    accepted_at TEXT NOT NULL DEFAULT '',
    suspended_at TEXT NOT NULL DEFAULT '',
    suspension_reason TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL DEFAULT '',
    closed_by TEXT NOT NULL DEFAULT '',
    handback_note TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (site_id IS NOT NULL OR chamber_id IS NOT NULL),
    CHECK (valid_until > valid_from),
    CHECK (status = 'draft' OR status = 'cancelled' OR issued_at <> ''),
    CHECK (status NOT IN ('active', 'suspended', 'closed') OR accepted_at <> ''
           OR status = 'closed'),
    CHECK (status <> 'suspended' OR suspension_reason <> ''),
    CHECK (status <> 'closed' OR (closed_at <> '' AND handback_note <> '')),
    CHECK (status <> 'cancelled' OR cancel_reason <> '')
);
CREATE INDEX idx_permits_status_valid
    ON permits(status, valid_from, valid_until);
CREATE INDEX idx_permits_chamber
    ON permits(chamber_id, status);
CREATE INDEX idx_permits_site
    ON permits(site_id, status);

CREATE TABLE permit_hazards (
    id INTEGER PRIMARY KEY,
    permit_id INTEGER NOT NULL REFERENCES permits(id),
    description TEXT NOT NULL,
    risk_level TEXT NOT NULL DEFAULT 'medium'
        CHECK (risk_level IN ('low', 'medium', 'high')),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_permit_hazards_permit ON permit_hazards(permit_id);

CREATE TABLE permit_controls (
    id INTEGER PRIMARY KEY,
    permit_id INTEGER NOT NULL REFERENCES permits(id),
    description TEXT NOT NULL,
    confirmed_at TEXT NOT NULL DEFAULT '',
    confirmed_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK ((confirmed_at = '') = (confirmed_by = ''))
);
CREATE INDEX idx_permit_controls_permit ON permit_controls(permit_id);

CREATE TABLE permit_isolations (
    id INTEGER PRIMARY KEY,
    permit_id INTEGER NOT NULL REFERENCES permits(id),
    point TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT 'lockout'
        CHECK (method IN ('lockout', 'tagout', 'valve_closed', 'blanked', 'other')),
    lock_reference TEXT NOT NULL DEFAULT '',
    isolated_at TEXT NOT NULL DEFAULT '',
    isolated_by TEXT NOT NULL DEFAULT '',
    restored_at TEXT NOT NULL DEFAULT '',
    restored_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK ((isolated_at = '') = (isolated_by = '')),
    CHECK ((restored_at = '') = (restored_by = '')),
    CHECK (restored_at = '' OR isolated_at <> '')
);
CREATE INDEX idx_permit_isolations_permit ON permit_isolations(permit_id);

CREATE TABLE permit_events (
    id INTEGER PRIMARY KEY,
    permit_id INTEGER NOT NULL REFERENCES permits(id),
    kind TEXT NOT NULL
        CHECK (kind IN ('created', 'issued', 'accepted', 'suspended',
                        'resumed', 'extended', 'closed', 'cancelled')),
    at TEXT NOT NULL,
    actor_name TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_permit_events_permit ON permit_events(permit_id, at, id);
"""

PERMITS_TABLES: tuple[str, ...] = (
    "permits",
    "permit_hazards",
    "permit_controls",
    "permit_isolations",
    "permit_events",
)


apply_permits_schema, permits_present, require_permits_schema = schema_functions(
    name="permits",
    label="permits",
    table_label="permit",
    tables=PERMITS_TABLES,
    ddl=PERMITS_DDL,
    missing=(
        "permit tables are missing from this database; "
        "upgrade Frostline so the permits migration runs"
    ),
    plural=True,
)
