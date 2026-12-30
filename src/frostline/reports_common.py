"""Shared helpers for the read-only report modules.

Percentages are rounded to two decimals and are ``None`` when the
denominator is zero, so "no capacity configured" never reads as 0%.
"""

from __future__ import annotations

import sqlite3

from frostline.sql_identifiers import sql_identifier


def _percent(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator * 100.0 / denominator, 2)


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> int:
    row = conn.execute(sql, params).fetchone()
    if row is None or row[0] is None:
        return 0
    return int(row[0])


def _counts_by_status(
    conn: sqlite3.Connection, table: str, statuses: tuple[str, ...]
) -> dict[str, int]:
    # Table names here are internal constants, never operator input;
    # the guard keeps that true if a caller ever passes text through.
    table = sql_identifier(table, field="table")
    rows = conn.execute(f"SELECT status, COUNT(*) AS n FROM {table} GROUP BY status")  # noqa: S608
    found = {str(row["status"]): int(row["n"]) for row in rows}
    return {status: found.get(status, 0) for status in statuses}
