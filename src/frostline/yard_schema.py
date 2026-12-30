"""Schema for yard spots, vehicles, stays, moves, and reefer checks.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`YARD_DDL` as the next migration in ``db_migrations.py``
and bumps ``SCHEMA_VERSION`` to match::

    from frostline.yard_schema import YARD_DDL

    MIGRATION_N = YARD_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_yard_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_yard_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is altered,
so the script is safe on any database that already has ``sites``,
``dock_carriers``, and ``dock_appointments``.

Model notes:

- A spot is a painted yard slot. Its kind says what may park there:
  ``trailer`` and ``container`` slots take matching equipment, and a
  ``reefer_plug`` slot additionally carries shore power, so only
  reefer equipment may occupy it (a dry trailer on a plug wastes the
  scarcest resource in the yard). A reefer may park unplugged on a
  plain slot; the stay simply reports ``plugged`` false.
- A vehicle is a trailer or container identified by plate. Reefer
  kinds carry an exact setpoint in integer milli-degrees Celsius and
  a tolerance; a temperature check further than the tolerance from
  the setpoint is an excursion.
- A stay is one visit: check-in to a spot, any number of moves, then
  check-out. Partial unique indexes enforce one parked vehicle per
  spot and one spot per vehicle at the database level, under the
  service guards. Every transition also appends to the move ledger,
  which is never updated, so "where was that trailer on Tuesday"
  stays answerable after the stay closes.
- A stay may name the dock appointment it serves. The link is a real
  foreign key because both records live here; it is optional because
  drop trailers often arrive before anyone books them a door.

Timestamps are stored UTC ISO strings, empty string meaning "has not
happened yet". Temperatures are integer milli-degrees throughout.
"""

from __future__ import annotations

from frostline.schema_common import RETIRED_REGISTER_TAIL_DDL, schema_functions

YARD_DDL = (
    """
CREATE TABLE yard_spots (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    site_id INTEGER REFERENCES sites(id),
    kind TEXT NOT NULL DEFAULT 'trailer'
        CHECK (kind IN ('trailer', 'container', 'reefer_plug')),
"""
    + RETIRED_REGISTER_TAIL_DDL
    + """
CREATE TABLE yard_vehicles (
    id INTEGER PRIMARY KEY,
    plate TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'trailer'
        CHECK (kind IN ('trailer', 'container',
                        'reefer_trailer', 'reefer_container')),
    carrier_id INTEGER REFERENCES dock_carriers(id),
    reefer_setpoint_milli INTEGER
        CHECK (reefer_setpoint_milli IS NULL
               OR reefer_setpoint_milli BETWEEN -80000 AND 80000),
    tolerance_milli INTEGER NOT NULL DEFAULT 2000
        CHECK (tolerance_milli BETWEEN 0 AND 20000),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'maintenance', 'retired')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    retired_at TEXT NOT NULL DEFAULT '',
    CHECK (status <> 'retired' OR retired_at <> ''),
    CHECK ((kind IN ('reefer_trailer', 'reefer_container'))
           = (reefer_setpoint_milli IS NOT NULL))
);

CREATE TABLE yard_stays (
    id INTEGER PRIMARY KEY,
    vehicle_id INTEGER NOT NULL REFERENCES yard_vehicles(id),
    spot_id INTEGER NOT NULL REFERENCES yard_spots(id),
    appointment_id INTEGER REFERENCES dock_appointments(id),
    status TEXT NOT NULL DEFAULT 'parked'
        CHECK (status IN ('parked', 'departed')),
    checked_in_at TEXT NOT NULL,
    checked_out_at TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (status <> 'departed' OR checked_out_at <> ''),
    CHECK (checked_out_at = '' OR checked_out_at >= checked_in_at)
);
CREATE UNIQUE INDEX idx_yard_stays_one_parked_vehicle
    ON yard_stays(vehicle_id) WHERE status = 'parked';
CREATE UNIQUE INDEX idx_yard_stays_one_parked_spot
    ON yard_stays(spot_id) WHERE status = 'parked';
CREATE INDEX idx_yard_stays_vehicle_time
    ON yard_stays(vehicle_id, checked_in_at);
CREATE INDEX idx_yard_stays_status_time
    ON yard_stays(status, checked_in_at);

CREATE TABLE yard_moves (
    id INTEGER PRIMARY KEY,
    stay_id INTEGER NOT NULL REFERENCES yard_stays(id),
    vehicle_id INTEGER NOT NULL REFERENCES yard_vehicles(id),
    from_spot_id INTEGER REFERENCES yard_spots(id),
    to_spot_id INTEGER REFERENCES yard_spots(id),
    kind TEXT NOT NULL CHECK (kind IN ('check_in', 'move', 'check_out')),
    moved_at TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    CHECK ((kind = 'check_in') = (from_spot_id IS NULL)),
    CHECK ((kind = 'check_out') = (to_spot_id IS NULL)),
    CHECK (from_spot_id IS NULL OR to_spot_id IS NULL
           OR from_spot_id <> to_spot_id)
);
CREATE INDEX idx_yard_moves_stay ON yard_moves(stay_id, moved_at);
CREATE INDEX idx_yard_moves_vehicle_time ON yard_moves(vehicle_id, moved_at);

CREATE TABLE yard_temp_checks (
    id INTEGER PRIMARY KEY,
    vehicle_id INTEGER NOT NULL REFERENCES yard_vehicles(id),
    stay_id INTEGER NOT NULL REFERENCES yard_stays(id),
    spot_id INTEGER NOT NULL REFERENCES yard_spots(id),
    checked_at TEXT NOT NULL,
    temp_milli INTEGER NOT NULL
        CHECK (temp_milli BETWEEN -80000 AND 80000),
    setpoint_milli INTEGER NOT NULL,
    tolerance_milli INTEGER NOT NULL CHECK (tolerance_milli >= 0),
    deviation_milli INTEGER NOT NULL,
    excursion INTEGER NOT NULL DEFAULT 0 CHECK (excursion IN (0, 1)),
    actor TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    CHECK (deviation_milli = temp_milli - setpoint_milli),
    CHECK (excursion = (ABS(deviation_milli) > tolerance_milli))
);
CREATE INDEX idx_yard_temp_checks_vehicle_time
    ON yard_temp_checks(vehicle_id, checked_at);
CREATE INDEX idx_yard_temp_checks_excursion
    ON yard_temp_checks(excursion, checked_at);
"""
)

YARD_TABLES: tuple[str, ...] = (
    "yard_spots",
    "yard_vehicles",
    "yard_stays",
    "yard_moves",
    "yard_temp_checks",
)


apply_yard_schema, yard_present, require_yard_schema = schema_functions(
    name="yard",
    label="yard",
    table_label="yard",
    tables=YARD_TABLES,
    ddl=YARD_DDL,
    missing=(
        "yard tables are missing from this database; upgrade Frostline so the yard migration runs"
    ),
    plural=True,
)
