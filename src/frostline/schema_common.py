"""Shared guards for the per-domain schema modules.

Every domain schema module carries its DDL plus three small
functions: apply it idempotently, report whether its tables exist,
and raise a typed error when they do not. The mechanics are the
same each time; only the table names, the DDL, and the wording of
the errors differ, so those stay in the domain module and the
mechanics live here once.

A partially present schema (some of a domain's tables exist, the
rest do not) is a real problem -- a migration half-ran or a table
was dropped -- so applying raises instead of papering over whichever
table went missing. A database with none of the tables simply gets
the DDL, and one with all of them is left alone.

Applying is not a second schema: each domain module's DDL constant
is the very script its numbered migration ships, so ``apply_*`` on
a migrated database is a no-op and can never produce a shape the
migrations do not. That equivalence is pinned by
``tests/test_review_round62.py``.

The billing schemas are the exception (re-runnable ``invoice_lines``
rebuild, prerequisite tables consulted by previews and guarded on
apply); that variant is ``schema_functions`` options, and the
defaults keep the behaviour above.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence

from frostline.errors import DatabaseError

# Closing columns of a register row that can be retired (dock doors,
# yard spots, cross-dock lanes): spliced into each domain's DDL so
# the retirement shape is spelled once. The composed scripts must
# stay byte-identical to the migrations already shipped.
RETIRED_REGISTER_TAIL_DDL = """    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'maintenance', 'retired')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    retired_at TEXT NOT NULL DEFAULT '',
    CHECK (status <> 'retired' OR retired_at <> '')
);
"""

# Closing columns of a one-active-hold register row (credit,
# quarantine, and supplier quality holds), after its own measured
# columns and its code check: the status, the creation and update
# stamps, and the release. Spliced into each domain's DDL so the
# hold shape is spelled once; the composed scripts must stay
# byte-identical to the migrations already shipped.
HOLD_REGISTER_TAIL_DDL = """    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'released')),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    released_at TEXT NOT NULL DEFAULT '',
    released_by TEXT NOT NULL DEFAULT '',
    release_note TEXT NOT NULL DEFAULT '',
"""


def hold_register_ddl(
    *,
    table: str,
    code_field: str,
    categories: Sequence[str],
) -> str:
    """DDL for a category/severity one-active-hold register.

    The registers that fence one thing off by a code (or a vehicle
    plate) with a category, a severity, a reason, and an optional
    review date all share this shape; only the table, the key
    field, and the category list differ. The first category is
    the column default, the category check wraps three values per
    line, and the indexes are the partial unique active-identity
    index plus the key/status lookup index (keyed by ``code_field``
    minus its ``_code``/``_plate`` suffix). The composed script
    must stay byte-identical to the migrations already shipped.
    """
    key = code_field.removesuffix("_code").removesuffix("_plate")
    quoted = [f"'{category}'" for category in categories]
    wrapped = ",\n                            ".join(
        ", ".join(quoted[start : start + 3]) for start in range(0, len(quoted), 3)
    )
    return (
        f"\nCREATE TABLE {table} (\n"
        "    id INTEGER PRIMARY KEY,\n"
        f"    {code_field} TEXT NOT NULL,\n"
        f"    category TEXT NOT NULL DEFAULT '{categories[0]}'\n"
        f"        CHECK (category IN ({wrapped})),\n"
        "    severity TEXT NOT NULL DEFAULT 'major'\n"
        "        CHECK (severity IN ('minor', 'major', 'critical')),\n"
        "    reason TEXT NOT NULL,\n"
        "    note TEXT NOT NULL DEFAULT '',\n"
        "    review_by TEXT NOT NULL DEFAULT '',\n"
        + HOLD_REGISTER_TAIL_DDL
        + f"    CHECK ({code_field} <> ''),\n"
        "    CHECK (reason <> ''),\n"
        "    CHECK ((status = 'released') = (released_at <> ''))\n"
        ");\n"
        f"CREATE UNIQUE INDEX idx_{table}_active_identity\n"
        f"    ON {table}({code_field})\n"
        "    WHERE status = 'active';\n"
        f"CREATE INDEX idx_{table}_{key}_status\n"
        f"    ON {table}({code_field}, status, created_at);\n"
    )


def existing_tables(conn: sqlite3.Connection, tables: Sequence[str]) -> set[str]:
    """Which of ``tables`` currently exist in the database."""
    if not tables:
        return set()
    placeholders = ", ".join("?" for _ in tables)
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "  # noqa: S608
            f"AND name IN ({placeholders})",
            tuple(tables),
        )
    }


def tables_present(conn: sqlite3.Connection, tables: Sequence[str]) -> bool:
    """True when every table in ``tables`` exists."""
    return set(tables) <= existing_tables(conn, tables)


def apply_schema(
    conn: sqlite3.Connection,
    *,
    label: str,
    tables: Sequence[str],
    ddl: str,
) -> None:
    """Create a domain's tables if they are not there yet.

    Idempotent when all of ``tables`` already exist; a partially
    present schema raises naming the missing tables.
    """
    existing = existing_tables(conn, tables)
    if set(tables) <= existing:
        return
    if existing:
        missing = sorted(set(tables) - existing)
        raise DatabaseError(
            f"{label} schema is partially present; missing tables: " + ", ".join(missing)
        )
    with conn:
        conn.executescript(ddl)


def require_tables(conn: sqlite3.Connection, tables: Sequence[str], message: str) -> None:
    """Raise a typed error with ``message`` unless all ``tables`` exist."""
    if not tables_present(conn, tables):
        raise DatabaseError(message)


def schema_functions(
    *,
    name: str,
    tables: Sequence[str],
    ddl: str,
    missing: str,
    label: str = "",
    table_label: str = "",
    plural: bool = False,
    present_tables: Sequence[str] | None = None,
    prerequisites: Sequence[str] = (),
    prerequisite_missing: str = "",
    apply_doc: str | None = None,
    present_doc: str | None = None,
    require_doc: str | None = None,
) -> tuple[
    Callable[[sqlite3.Connection], None],
    Callable[[sqlite3.Connection], bool],
    Callable[[sqlite3.Connection], None],
]:
    """The apply/present/require trio for one register.

    A domain schema module binds its own wording once --
    ``apply_<name>_schema, <name>_present, require_<name>_schema =
    schema_functions(...)`` -- instead of spelling the same three
    one-line delegations. ``label`` names the register in the
    partially-present error, ``table_label`` is the noun phrase
    the docstrings use, and ``missing`` is the typed error raised
    when the table is absent. ``plural`` switches the docstrings
    to the multi-table wording ("tables ... they ...") for a
    register spanning several tables.

    ``present_tables``/``prerequisites``/``prerequisite_missing``
    spell the billing variant: present consults prerequisite tables
    too, applying returns when present, guards the prerequisites,
    then runs the re-runnable DDL (no partially-present refusal).
    The ``*_doc`` options override the generated docstrings;
    ``label``/``table_label`` feed only that refusal and those
    docstrings, so a billing module omits them.
    """

    def apply(conn: sqlite3.Connection) -> None:
        if prerequisites:
            if not present(conn):
                require_tables(conn, prerequisites, prerequisite_missing)
                with conn:
                    conn.executescript(ddl)
        else:
            apply_schema(conn, label=label, tables=tables, ddl=ddl)

    def present(conn: sqlite3.Connection) -> bool:
        return tables_present(conn, tables if present_tables is None else present_tables)

    def require(conn: sqlite3.Connection) -> None:
        require_tables(conn, tables, missing)

    apply.__name__ = apply.__qualname__ = f"apply_{name}_schema"
    present.__name__ = present.__qualname__ = f"{name}_present"
    require.__name__ = require.__qualname__ = f"require_{name}_schema"
    if plural:
        apply.__doc__ = (
            f"Create the {table_label} tables if they are not there yet.\n\n"
            "    Idempotent when the tables already exist.\n    "
        )
        present.__doc__ = f"Whether the {table_label} tables exist (for doctor/health)."
        require.__doc__ = f"Raise a typed error when the {table_label} tables are absent."
    else:
        apply.__doc__ = (
            f"Create the {table_label} table if it is not there yet.\n\n"
            "    Idempotent when the table already exists.\n    "
        )
        present.__doc__ = f"Whether the {table_label} table exists (for doctor/health)."
        require.__doc__ = f"Raise a typed error when the {table_label} table is absent."
    for fn, doc in ((apply, apply_doc), (present, present_doc), (require, require_doc)):
        if doc is not None:
            fn.__doc__ = doc
    return apply, present, require
