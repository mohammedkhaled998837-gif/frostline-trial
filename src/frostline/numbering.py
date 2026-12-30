"""Document numbering shared by every domain that issues references.

Claims, appointments, tasks, recalls, returns, waves, work orders,
tempering jobs, and site transfers all number documents
``PREFIX-YYYY-NNNN``. The next number is reconciled against the
numbers already issued for the current UTC year — the highest
numeric suffix wins — so imported or non-sequential numbers never
collide with a fresh one. Suffixes longer than ten digits are
ignored: they cannot have been issued here and would overflow the
zero-padded format.

Callers run this inside their write transaction, like every other
check-then-insert in the codebase.
"""

from __future__ import annotations

import re
import sqlite3

from frostline import db
from frostline.sql_identifiers import sql_identifier
from frostline.timeutil import today_utc


def next_document_number(
    conn: sqlite3.Connection, *, prefix: str, table: str, column: str = "number"
) -> str:
    """Next ``<prefix>-YYYY-NNNN`` for ``table.column`` this UTC year."""
    table = sql_identifier(table, field="table")
    column = sql_identifier(column, field="column")
    year_prefix = f"{prefix}-{today_utc().year}-"
    rows = conn.execute(
        f"SELECT {column} FROM {table} WHERE {column} LIKE ?",  # noqa: S608
        (year_prefix + "%",),
    ).fetchall()
    highest = max(
        (
            int(str(row[column])[len(year_prefix) :])
            for row in rows
            if str(row[column])[len(year_prefix) :].isdigit()
            and len(str(row[column])[len(year_prefix) :]) <= 10
        ),
        default=0,
    )
    return f"{year_prefix}{highest + 1:04d}"


def next_sequence_number(
    conn: sqlite3.Connection, *, prefix: str, table: str, year: int, setting_key: str
) -> str:
    """Next ``<prefix>-YYYY-NNNN`` from a settings-backed sequence.

    Invoices and credit notes keep their counter in ``settings`` but
    reconcile it against numbers already issued, so a restored or
    hand-seeded database can never reissue a taken number. Call
    inside the write transaction.
    """
    table = sql_identifier(table, field="table")
    pattern = re.compile(rf"^{prefix}-(\d{{4}})-(\d+)$")
    raw = db.get_setting(conn, setting_key)
    highest = int(raw) if raw.isdigit() else 0
    for row in conn.execute(
        f"SELECT number FROM {table} WHERE number LIKE ?",  # noqa: S608
        (f"{prefix}-{year}-%",),
    ):
        match = pattern.match(str(row["number"]))
        if match is not None:
            highest = max(highest, int(match.group(2)))
    sequence = highest + 1
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (setting_key, str(sequence)),
    )
    return f"{prefix}-{year}-{sequence:04d}"
