"""Energy handlers for snapshot import (format version 3).

Meters and tariffs are keyed by code; readings, which have no code,
are keyed by meter code plus read timestamp. A retired meter is
terminal: an identical re-import converges, any rewrite is refused,
and new readings cannot be added to a retired meter this import did
not itself create (restoring finished history into a fresh database
still works, because the meter arrives in the same document).
Readings keep the service layer's monotonic-dial rule against their
neighbours, on insert and on update alike, so an imported set can
never leave a meter's dial running backwards.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _date,
    _int,
    _opt_date,
    _optional_code,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.sql_identifiers import sql_identifier
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_METER_STATUSES = ("active", "retired")


def _scope_row(imp: _Importer, table: str, entity: str, code: str) -> Any:
    table = sql_identifier(table, field="table")
    row = imp.conn.execute(f"SELECT * FROM {table} WHERE code = ?", (code,)).fetchone()  # noqa: S608
    if row is None:
        raise NotFoundError(entity, code)
    return row


def _guard_dead_scope(
    imp: _Importer,
    *,
    meter_code: str,
    chamber: Any,
    site: Any,
    existing_row: Any,
) -> None:
    """Refuse to place a meter on a decommissioned chamber/closed site.

    Mirrors ``energy.create_meter``. An identical re-import of a meter
    already sitting in a since-closed scope converges; only a new
    meter, or one the snapshot moves into the dead scope, is refused.
    A scope created by this same import is a restore, not a move.
    """
    for entity, row, dead in (
        ("chamber", chamber, "decommissioned"),
        ("site", site, "closed"),
    ):
        if row is None or str(row["status"]) != dead:
            continue
        if imp.was_created(f"{entity}s", str(row["code"])):
            continue
        if existing_row is not None and existing_row[f"{entity}_id"] == row["id"]:
            continue
        raise StateError(
            f"meter {meter_code}: {entity} {row['code']} is {dead} and cannot take a meter"
        )


def import_energy_meters(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "name",
        "chamber_id",
        "site_id",
        "status",
        "serial_number",
        "installed_on",
        "retired_on",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="meter code")
        chamber_code = _optional_code(row, "chamber_code")
        site_code = _optional_code(row, "site_code")
        if bool(chamber_code) == bool(site_code):
            raise ValidationError(f"meter {code} needs exactly one of chamber or site")
        chamber = _scope_row(imp, "chambers", "chamber", chamber_code) if chamber_code else None
        site = _scope_row(imp, "sites", "site", site_code) if site_code else None
        status = require_choice(
            _text(row, "status", default="active"), _METER_STATUSES, field="status"
        )
        installed_on = _opt_date(row, "installed_on")
        retired_on = _opt_date(row, "retired_on")
        if installed_on and retired_on and retired_on < installed_on:
            raise ValidationError(f"meter {code}: retired before it was installed")
        if status == "retired" and not retired_on:
            raise ValidationError(f"meter {code} is retired but has no retired_on date")
        if status == "active" and retired_on:
            raise ValidationError(f"meter {code} is active but carries a retired_on date")
        values = (
            require_text(_text(row, "name"), field="name"),
            int(chamber["id"]) if chamber is not None else None,
            int(site["id"]) if site is not None else None,
            status,
            optional_text(_text(row, "serial_number"), field="serial_number", max_length=100),
            installed_on,
            retired_on,
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM energy_meters WHERE code = ?", (code,)
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        if existing is None or imp.on_conflict == "update":
            _guard_dead_scope(
                imp, meter_code=code, chamber=chamber, site=site, existing_row=existing_row
            )
        _terminal_field_upsert(
            imp,
            "energy_meters",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"meter {code}",
            terminal_statuses=("retired",),
            key_field="code",
        )

    imp._each("energy_meters", rows, handle)


def import_energy_tariffs(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="tariff code")
        effective_from = _date(row, "effective_from")
        effective_to = _opt_date(row, "effective_to")
        if effective_to and effective_to < effective_from:
            raise ValidationError(f"tariff {code}: effective_to is before effective_from")
        values = (
            require_text(_text(row, "name"), field="name"),
            require_non_negative_int(_int(row, "cents_per_kwh"), field="cents_per_kwh"),
            effective_from,
            effective_to,
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM energy_tariffs WHERE code = ?", (code,)
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        imp.upsert(
            "energy_tariffs",
            code,
            existing,
            insert_sql=(
                "INSERT INTO energy_tariffs (code, name, cents_per_kwh, "
                "effective_from, effective_to, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(code, *values, _timestamp(row, "created_at")),
            update_sql=(
                "UPDATE energy_tariffs SET name = ?, cents_per_kwh = ?, "
                "effective_from = ?, effective_to = ?, note = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
        )

    imp._each("energy_tariffs", rows, handle)


# Meter readings live in energy_snapshot_readings; re-exported here so
# handler discovery and existing imports see one energy import module.
from frostline.energy_snapshot_readings import (  # noqa: E402
    _READING_KINDS,  # noqa: F401
    _guard_monotonic,  # noqa: F401
    import_energy_meter_readings,  # noqa: F401
)
