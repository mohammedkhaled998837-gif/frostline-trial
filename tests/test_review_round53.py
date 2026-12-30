"""Round 53 review pins: dynamic SQL identifiers fail closed.

Values were already bound everywhere; the remaining dynamic SQL is
identifier interpolation (table/column/order names) in shared
helpers whose callers pass literals. These pins prove a hostile
identifier handed to those helpers is refused with a typed error
instead of reaching SQLite, and that a hostile table name already
in the database is counted safely by quoting.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import db
from frostline.errors import ValidationError
from frostline.numbering import next_document_number, next_sequence_number
from frostline.reports_common import _counts_by_status
from frostline.sites_common import linked_id
from frostline.timeutil import insert_stamped
from frostline.validation_query import search_page

HOSTILE = "customers; DROP TABLE customers--"


@pytest.fixture()
def conn() -> sqlite3.Connection:
    connection = db.connect(":memory:")
    db.migrate(connection)
    return connection


def test_insert_stamped_refuses_hostile_table(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        insert_stamped(
            conn,
            HOSTILE,
            ("code",),
            ("ACME",),
            stamp="2026-01-01T00:00:00Z",
            actor="tester",
        )


def test_insert_stamped_refuses_hostile_field(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        insert_stamped(
            conn,
            "customers",
            ("code) VALUES ('x'); DROP TABLE customers--",),
            ("ACME",),
            stamp="2026-01-01T00:00:00Z",
            actor="tester",
        )


def test_numbering_refuses_hostile_table_and_column(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        next_document_number(conn, prefix="CLM", table=HOSTILE)
    with pytest.raises(ValidationError):
        next_document_number(conn, prefix="CLM", table="claims", column=HOSTILE)
    with pytest.raises(ValidationError):
        next_sequence_number(
            conn, prefix="INV", table=HOSTILE, year=2026, setting_key="invoice_seq"
        )


def test_counts_by_status_refuses_hostile_table(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        _counts_by_status(conn, HOSTILE, ("active",))


def test_search_page_refuses_hostile_table_and_order(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        search_page(
            conn,
            HOSTILE,
            status=None,
            choices=("active",),
            field="status",
            search=None,
            search_columns=("code",),
            limit=10,
            offset=0,
        )
    with pytest.raises(ValidationError):
        search_page(
            conn,
            "customers",
            status=None,
            choices=("active",),
            field="status",
            search=None,
            search_columns=("code",),
            limit=10,
            offset=0,
            order_by="code; DROP TABLE customers--",
        )


def test_linked_id_refuses_hostile_table(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        linked_id(conn, "ACME", HOSTILE, "customer", None)


def test_table_counts_quotes_hostile_table_name(conn: sqlite3.Connection) -> None:
    conn.execute('CREATE TABLE "odd ""quoted"" name" (id INTEGER)')
    conn.execute('INSERT INTO "odd ""quoted"" name" VALUES (1)')
    counts = db.table_counts(conn)
    assert counts['odd "quoted" name'] == 1
    assert counts["customers"] == 0
