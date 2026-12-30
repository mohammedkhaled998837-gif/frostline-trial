"""Shared fixtures: an in-memory database and small factory helpers.

The schema is built once per session by the real ``frostline.db.connect``
(all numbered migrations), and every test receives its own clean copy of
that database through ``Connection.backup``. Rebuilding every migration
for every test was the bulk of the suite's run time; a backup copy carries
the identical schema and seed rows. Tests that exercise migrations or
opening a new database file call ``frostline.db.connect`` themselves and
still build from scratch.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import db as db_module


@pytest.fixture(scope="session")
def template_db() -> Iterator[sqlite3.Connection]:
    """The fully migrated database, built once and only ever copied."""
    connection = db_module.connect(":memory:")
    yield connection
    connection.close()


@pytest.fixture()
def conn(template_db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    template_db.backup(connection)
    # The same PRAGMAs frostline.db.connect applies to a fresh database.
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA busy_timeout = 5000")
    yield connection
    connection.close()
