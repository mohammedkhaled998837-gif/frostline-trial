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
from datetime import date

import pytest

import desk_day
from frostline import billing_invoice_store, billing_rates
from frostline import db as db_module

# Install before any test module is imported, so module-level dates
# computed from the program clock (a future expiry, yesterday) are
# desk-day dates too, whatever the real calendar says.
desk_day.install()


@pytest.fixture(autouse=True)
def desk_clock() -> None:
    """Every test starts at the beginning of the desk day.

    The program's one time source, ``frostline.timeutil.utcnow``,
    reads the desk clock (see ``desk_day``), which then ticks at
    normal speed. Tests that pin their own clock for a guard (the
    finished-period and future-rejection tests) override this with
    their own timing, as before.
    """
    desk_day.install()
    desk_day.reset()


@pytest.fixture(autouse=True)
def billing_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the billing clock after the suite's fictional periods.

    An invoice is only for a finished period (last day before
    today), and issuing refuses a draft created before its period
    had finished. The seeded billing periods run through December
    2026 (with a few January 2027 previews), so the billing "today"
    and the draft-creation stamp are fixed at 2027-02-01 to keep
    those exact amounts independent of the real date the suite runs
    on. Tests for the finished-period guard itself override this
    with their own fixed clock.
    """
    monkeypatch.setattr(billing_rates, "today_utc", lambda: date(2027, 2, 1))
    monkeypatch.setattr(billing_invoice_store, "now_ts", lambda: "2027-02-01T00:00:00Z")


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
