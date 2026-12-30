"""Schema for workforce scheduling: rotas, swaps, and time off.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`SCHEDULING_DDL` as the next migration in
``db_migrations.py`` and bumps ``SCHEMA_VERSION`` to match::

    from frostline.scheduling_schema import SCHEDULING_DDL

    MIGRATION_N = SCHEDULING_DDL
    MIGRATIONS = (..., (N, MIGRATION_N))   # and SCHEMA_VERSION = N

Until that lands, :func:`apply_scheduling_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_scheduling_schema` so an older
database fails with a typed error instead of a raw sqlite message.

Only new tables and indexes are created. The one existing table
referenced is ``labour_workers``: scheduling plans future work for
the same roster the labour unit pays, so workers are shared, never
duplicated. Apply this schema only on a database that already has
the labour tables (every migrated database does).

Model notes:

- A *pattern* is a repeating rota template: a cycle of days, each
  either a work day (start minute of day, duration, break, role) or
  a rest day. Patterns are immutable once created; retire and
  replace instead of editing, so roster entries already generated
  keep meaning what they meant.
- An *assignment* puts one worker on one pattern from an anchor
  date. Generating a roster expands the pattern into explicit
  *roster entries* — one row per work day with concrete UTC start
  and end timestamps — because swaps, leave, and coverage all act
  on concrete days, not on the template.
- Roster entries are the plan; ``labour_shifts`` remain the record
  of shifts actually worked and paid. Scheduling never writes
  labour shifts.
- Time-off balances are a signed ledger in whole minutes
  (accruals positive, usage negative), never a stored total that
  can drift from its history. Monthly accruals carry their period
  so re-running a month cannot double-credit anyone.
- Coverage requirements state, per weekday, role, and shift start,
  how many scheduled workers a day needs; the coverage report
  compares them with the roster.

Dates are ``YYYY-MM-DD``; timestamps are UTC ISO strings, empty
string meaning "has not happened yet".
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

SCHEDULING_TABLES: tuple[str, ...] = (
    "scheduling_patterns",
    "scheduling_pattern_days",
    "scheduling_assignments",
    "scheduling_leave_requests",
    "scheduling_roster_entries",
    "scheduling_swap_requests",
    "scheduling_leave_policies",
    "scheduling_leave_ledger",
    "scheduling_coverage_requirements",
)


# The DDL itself lives in ``scheduling_schema_ddl`` (split for size);
# re-exported here so callers see one scheduling schema module.
from frostline.scheduling_schema_ddl import SCHEDULING_DDL as SCHEDULING_DDL  # noqa: E402, PLC0414

apply_scheduling_schema, scheduling_present, require_scheduling_schema = schema_functions(
    name="scheduling",
    label="scheduling",
    table_label="scheduling",
    tables=SCHEDULING_TABLES,
    ddl=SCHEDULING_DDL,
    missing=(
        "scheduling tables are missing from this database; "
        "upgrade Frostline so the scheduling migration runs"
    ),
    plural=True,
)
