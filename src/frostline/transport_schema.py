"""Schema for outbound delivery routes, stops, and temperature checks.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`TRANSPORT_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.transport_schema import TRANSPORT_DDL

    MIGRATION_N = TRANSPORT_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_transport_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_transport_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created; nothing existing is altered,
so the script is safe on any database that already has ``orders``.

Model notes:

- A route is one vehicle's delivery run on one calendar date. The
  vehicle is named by plate text, the same identifier the yard uses,
  but the route deliberately does not require a yard registry row:
  hired transport runs plates the yard has never seen.
- A stop links a route to one order, in sequence. Proof of delivery
  (received quantity, signature, exception) is recorded on the stop
  and never mutates order fulfilment: the order ledger stays the
  record of picking and shipping, the stop is the record of what the
  customer signed for at the door.
- Route costs are exact integer cents split by kind (fuel, tolls,
  driver) so cost-per-stop reporting never touches floats.
- Temperature checks are manual readings taken on the route. The
  route may carry a temperature band; a check outside it is an
  excursion, judged against the band as recorded on the route.
- One order may sit on only one open (planned or in-progress) route
  at a time, checked by the service inside the write transaction
  (the open state lives on the route, so no index can express it).

Timestamps are stored UTC ISO strings, empty string meaning "has not
happened yet". Route dates are ``YYYY-MM-DD`` calendar dates.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

TRANSPORT_DDL = """
CREATE TABLE transport_routes (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    route_date TEXT NOT NULL,
    vehicle_plate TEXT NOT NULL,
    driver_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned'
        CHECK (status IN ('planned', 'in_progress', 'completed', 'cancelled')),
    planned_depart_at TEXT NOT NULL DEFAULT '',
    departed_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '',
    temp_min_milli INTEGER
        CHECK (temp_min_milli IS NULL
               OR temp_min_milli BETWEEN -80000 AND 80000),
    temp_max_milli INTEGER
        CHECK (temp_max_milli IS NULL
               OR temp_max_milli BETWEEN -80000 AND 80000),
    fuel_cents INTEGER NOT NULL DEFAULT 0 CHECK (fuel_cents >= 0),
    tolls_cents INTEGER NOT NULL DEFAULT 0 CHECK (tolls_cents >= 0),
    driver_cents INTEGER NOT NULL DEFAULT 0 CHECK (driver_cents >= 0),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (temp_min_milli IS NULL OR temp_max_milli IS NULL
           OR temp_min_milli <= temp_max_milli),
    CHECK (status NOT IN ('in_progress', 'completed') OR departed_at <> ''),
    CHECK (status <> 'completed' OR completed_at <> ''),
    CHECK (status <> 'cancelled' OR cancelled_at <> '')
);
CREATE INDEX idx_transport_routes_date_status
    ON transport_routes(route_date, status);
CREATE INDEX idx_transport_routes_plate
    ON transport_routes(vehicle_plate, route_date);

CREATE TABLE transport_stops (
    id INTEGER PRIMARY KEY,
    route_id INTEGER NOT NULL REFERENCES transport_routes(id),
    sequence INTEGER NOT NULL CHECK (sequence > 0),
    order_id INTEGER NOT NULL REFERENCES orders(id),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'arrived', 'delivered', 'failed')),
    planned_at TEXT NOT NULL DEFAULT '',
    arrived_at TEXT NOT NULL DEFAULT '',
    departed_at TEXT NOT NULL DEFAULT '',
    expected_qty INTEGER NOT NULL CHECK (expected_qty >= 0),
    received_qty INTEGER CHECK (received_qty IS NULL OR received_qty >= 0),
    signature_name TEXT NOT NULL DEFAULT '',
    exception_kind TEXT NOT NULL DEFAULT ''
        CHECK (exception_kind IN ('', 'short', 'damaged', 'refused',
                                  'late', 'other')),
    exception_note TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (route_id, sequence),
    UNIQUE (route_id, order_id),
    CHECK (status NOT IN ('delivered', 'failed') OR departed_at <> ''),
    CHECK (status <> 'delivered' OR received_qty IS NOT NULL)
);
CREATE INDEX idx_transport_stops_route
    ON transport_stops(route_id, sequence);
CREATE INDEX idx_transport_stops_order ON transport_stops(order_id);

CREATE TABLE transport_temp_checks (
    id INTEGER PRIMARY KEY,
    route_id INTEGER NOT NULL REFERENCES transport_routes(id),
    checked_at TEXT NOT NULL,
    temp_milli INTEGER NOT NULL CHECK (temp_milli BETWEEN -80000 AND 80000),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_transport_temp_checks_route
    ON transport_temp_checks(route_id, checked_at);
"""

TRANSPORT_TABLES: tuple[str, ...] = (
    "transport_routes",
    "transport_stops",
    "transport_temp_checks",
)


apply_transport_schema, transport_present, require_transport_schema = schema_functions(
    name="transport",
    label="transport",
    table_label="transport",
    tables=TRANSPORT_TABLES,
    ddl=TRANSPORT_DDL,
    missing=(
        "transport tables are missing from this database; "
        "upgrade Frostline so the transport migration runs"
    ),
    plural=True,
)
