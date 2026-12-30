"""Round 56 review pins: interchange SQL identifiers fail closed.

Snapshot import helpers interpolate table/column names their
handlers spell as literals; values travel bound. These pins prove
a hostile identifier handed to those helpers is refused with a
typed error instead of reaching SQLite, matching the round-53
guards on the service-layer helpers.
"""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from frostline import db
from frostline.errors import ValidationError
from frostline.interchange_import_billing import _import_billing_link
from frostline.interchange_import_common import (
    _existing_row,
    _require_register_row,
    _resolve_code,
)
from frostline.interchange_import_energy import _scope_row
from frostline.interchange_import_guards import _refuse_door_window_overlap, _siblings
from frostline.interchange_import_holds import _refuse_second_active
from frostline.interchange_import_upserts import _field_upsert

HOSTILE = "customers; DROP TABLE customers--"


@pytest.fixture()
def conn() -> sqlite3.Connection:
    connection = db.connect(":memory:")
    db.migrate(connection)
    return connection


def _imp(conn: sqlite3.Connection) -> Any:
    return SimpleNamespace(conn=conn)


def test_register_row_refuses_hostile_table(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        _require_register_row(_imp(conn), "ACME", HOSTILE, "hold", "customer", "customer", "holds")


def test_resolve_code_refuses_hostile_table(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        _resolve_code(conn, HOSTILE, "customer", "ACME")


def test_existing_row_refuses_hostile_table_and_column(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        _existing_row(conn, HOSTILE, "code", "ACME")
    with pytest.raises(ValidationError):
        _existing_row(conn, "customers", "code = ? OR 1=1 --", "ACME")


def test_scope_row_refuses_hostile_table(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        _scope_row(_imp(conn), HOSTILE, "chamber", "CH-1")


def test_siblings_refuses_hostile_table_and_parent(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        _siblings(conn, HOSTILE, "parent_id", 1)
    with pytest.raises(ValidationError):
        _siblings(conn, "invoice_lines", "parent_id = ? OR 1=1 --", 1)


def test_door_window_refuses_hostile_table_and_detail(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        _refuse_door_window_overlap(
            _imp(conn),
            HOSTILE,
            "active",
            "active",
            "reason",
            "clash",
            ("D-1", "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"),
            None,
        )
    with pytest.raises(ValidationError):
        _refuse_door_window_overlap(
            _imp(conn),
            "dock_blackouts",
            "active",
            "active",
            "reason FROM dock_blackouts--",
            "clash",
            ("D-1", "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"),
            None,
        )


def test_second_active_refuses_hostile_table_and_key(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        _refuse_second_active(
            _imp(conn),
            ("ACME", "active"),
            None,
            table=HOSTILE,
            key_field="customer_code",
            fields=("customer_code", "status"),
            entity="customer",
            hold_name="credit hold",
        )
    with pytest.raises(ValidationError):
        _refuse_second_active(
            _imp(conn),
            ("ACME", "active"),
            None,
            table="credit_holds",
            key_field="customer_code = ? OR 1=1 --",
            fields=("customer_code = ? OR 1=1 --", "status"),
            entity="customer",
            hold_name="credit hold",
        )


def test_field_upsert_refuses_hostile_table_and_fields(conn: sqlite3.Connection) -> None:
    imp = _imp(conn)
    imp.upsert = lambda *args, **kwargs: None
    with pytest.raises(ValidationError):
        _field_upsert(
            imp,
            "customers",
            "ACME",
            None,
            table=HOSTILE,
            fields=("name",),
            values=("Acme",),
            insert_values=("ACME", "Acme"),
            insert_prefix=("code",),
        )
    with pytest.raises(ValidationError):
        _field_upsert(
            imp,
            "customers",
            "ACME",
            None,
            table="customers",
            fields=("name = ?; DROP TABLE customers--",),
            values=("Acme",),
            insert_values=("ACME", "Acme"),
            insert_prefix=("code",),
        )


def test_billing_link_refuses_hostile_table(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        _import_billing_link(
            _imp(conn),
            table=HOSTILE,
            key="INV-1",
            fields=("released_at",),
            values=("",),
            insert_prefix=(),
            prefix_values=(),
            existing_where="invoice_id = ?",
            existing_params=(1,),
            active_where="b.invoice_id = ?",
            active_params=(1, 1),
            conflict_phrase="already billed",
            history_label="billing link",
        )
