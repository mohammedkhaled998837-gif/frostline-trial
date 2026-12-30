"""Round 62 review pins: schema second path and import robustness.

The per-domain ``apply_<x>_schema`` functions are a second path to
the same schema the numbered migrations build. They must never
produce a schema the migrations do not: every DDL constant a schema
module exports is a shipped migration (tail fragments spliced into
a shipped script excepted), every ``<x>_present`` holds on a
migrated database, and applying any domain schema to a migrated
database changes nothing.

Import robustness: the snapshot handler scan must name a missing
or duplicated handler with a typed error instead of ``StopIteration``
or silently picking the first, and the per-row import runners must
report expected row failures while letting unexpected errors
propagate instead of recording them as row errors.
"""

from __future__ import annotations

import csv
import importlib
import io
import pkgutil
import sqlite3
import types

import pytest

import frostline
from frostline import interchange_import, transfer_import_core
from frostline.db_migrations import MIGRATIONS
from frostline.errors import DatabaseError, ValidationError
from frostline.interchange_import import _Importer


def _schema_modules() -> list[types.ModuleType]:
    return [
        importlib.import_module(f"frostline.{info.name}")
        for info in pkgutil.iter_modules(frostline.__path__)
        if info.name.endswith("_schema")
    ]


def _dump(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return [
        tuple(row)
        for row in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        )
    ]


def test_every_schema_ddl_is_a_shipped_migration() -> None:
    shipped = {script for _version, script in MIGRATIONS}
    orphans = []
    for module in _schema_modules():
        for name in dir(module):
            if not name.endswith("_DDL") or name.endswith("_TAIL_DDL"):
                continue
            ddl = getattr(module, name)
            if isinstance(ddl, str) and ddl not in shipped:
                orphans.append(f"{module.__name__}.{name}")
    assert orphans == []


def test_apply_schema_is_noop_on_migrated_database(conn: sqlite3.Connection) -> None:
    before = _dump(conn)
    for module in _schema_modules():
        for name in sorted(dir(module)):
            if name.startswith("apply_") and name.endswith("_schema"):
                getattr(module, name)(conn)
                assert _dump(conn) == before, f"{module.__name__}.{name} changed the schema"
            if name.endswith("_present") and name != "tables_present":
                assert getattr(module, name)(conn) is True, f"{module.__name__}.{name}"


def test_handler_scan_names_missing_handler() -> None:
    with pytest.raises(DatabaseError, match="no snapshot import handler"):
        interchange_import._handler_for("no_such_entity", interchange_import._HANDLER_MODULES)


def test_handler_scan_names_duplicate_handler() -> None:
    first = types.SimpleNamespace(import_widgets=lambda row: None)
    second = types.SimpleNamespace(import_widgets=lambda row: None)
    with pytest.raises(DatabaseError, match="duplicate snapshot import handler"):
        interchange_import._handler_for("widgets", (first, second))


def test_snapshot_row_unexpected_error_propagates(conn: sqlite3.Connection) -> None:
    importer = _Importer(conn, on_conflict="skip", actor="ops")

    def boom(row: dict[str, object]) -> None:
        raise RuntimeError("handler bug")

    with pytest.raises(RuntimeError, match="handler bug"):
        importer._each("customers", [{"code": "ACME"}], boom)
    assert importer.errors == []


def test_snapshot_row_expected_error_is_reported(conn: sqlite3.Connection) -> None:
    importer = _Importer(conn, on_conflict="skip", actor="ops")

    def refuse(row: dict[str, object]) -> None:
        raise ValidationError("bad row")

    importer._each("customers", [{"code": "ACME"}], refuse)
    assert importer.errors == [{"entity": "customers", "key": "#0", "error": "bad row"}]


def test_csv_row_unexpected_error_propagates(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_conn: sqlite3.Connection, _row: dict[str, str]) -> str:
        raise RuntimeError("importer bug")

    monkeypatch.setitem(transfer_import_core._ROW_IMPORTERS, "customers", boom)
    reader = csv.DictReader(io.StringIO("code,name\nACME,Acme\n"))
    summary: dict[str, object] = {"total_rows": 0, "errors": [], "created": 0}
    with pytest.raises(RuntimeError, match="importer bug"):
        transfer_import_core._run_rows(
            conn,
            "customers",
            reader,
            ["code", "name"],
            actor="ops",
            skip_errors=True,
            summary=summary,  # type: ignore[arg-type]
        )
    assert summary["errors"] == []
