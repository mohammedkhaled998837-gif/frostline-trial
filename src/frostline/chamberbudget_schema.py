"""Schema for monthly chamber energy budgets.

:data:`CHAMBERBUDGET_DDL` is wired into the numbered
migrations as migration 63, after calibration reminders (62);
:func:`apply_chamberbudget_schema` also creates the table
directly (that is how the tests build their databases), and
service entry points call :func:`require_chamberbudget_schema`
so an older database fails with a typed error instead of a raw
sqlite message.

One new table is created; nothing existing is altered. A budget
pins one chamber to one calendar month (``YYYY-MM``) and a
ceiling in exact integer milli-kWh, the same milli-unit
discipline meter readings use, so variance arithmetic never
touches a float. The chamber is stored as canonical text with
no foreign key, the same shape defrost schedules use, so a
budget can be recorded before the chamber register exists; the
service judges the chamber against the register whenever it is
present. ``alert_percent`` is the share of the ceiling at
which the variance report starts calling the month tight.
Timestamps are stored as UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

CHAMBERBUDGET_DDL = """
CREATE TABLE chamber_energy_budgets (
    id INTEGER PRIMARY KEY,
    chamber_code TEXT NOT NULL,
    period_month TEXT NOT NULL,
    budget_milli_kwh INTEGER NOT NULL
        CHECK (budget_milli_kwh BETWEEN 1 AND 1000000000000),
    alert_percent INTEGER NOT NULL DEFAULT 90
        CHECK (alert_percent BETWEEN 1 AND 200),
    note TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (chamber_code <> '' AND period_month <> '')
);
CREATE UNIQUE INDEX idx_chamber_energy_budget_month
    ON chamber_energy_budgets(chamber_code, period_month);
CREATE INDEX idx_chamber_energy_budget_period
    ON chamber_energy_budgets(period_month, chamber_code);
"""

CHAMBERBUDGET_TABLES: tuple[str, ...] = ("chamber_energy_budgets",)


apply_chamberbudget_schema, chamberbudget_present, require_chamberbudget_schema = schema_functions(
    name="chamberbudget",
    label="chamber energy budgets",
    table_label="budget",
    tables=CHAMBERBUDGET_TABLES,
    ddl=CHAMBERBUDGET_DDL,
    missing=(
        "chamber energy budget tables are missing from this database; "
        "upgrade Frostline so the chamber energy budget migration runs"
    ),
)
