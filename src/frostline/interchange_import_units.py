"""Unit and holiday handlers for snapshot import (version 23).

A unit is named by its code. Its dimension and exact rational
factor are immutable -- redefining ``lb`` would change what every
quantity recorded in pounds means -- so a code already registered
with a different definition is refused under every conflict
policy, the seed's own contract; name, description, and the
retired lifecycle reconcile normally (retiring is reversible).
Row shapes are judged canonical, exactly as the service stores
them: a reduced factor, a spacing-collapsed name, and a retired
stamp that agrees with the status. A dimension's base unit can
never arrive retired or redefined.

A holiday is named by its stored date, site code, and name and
reconciles normally; deleting one is outright, so nothing about
it is terminal. An empty site code is a global holiday; a named
site must already exist (the sites section restores first), so a
typo cannot create a holiday no calendar will ever show -- the
same existence rule the service applies when the sites register
is present.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, ValidationError
from frostline.holidays import _clean_name as _clean_holiday_name
from frostline.interchange_import_common import (
    _canonical,
    _flag,
    _int,
    _opt_timestamp,
    _required_timestamp,
    _text,
)
from frostline.units_common import (
    BASE_CODES,
    DIMENSIONS,
    STATUSES,
    check_reserved,
    clean_code,
    clean_factor,
    clean_name,
    clean_text,
)
from frostline.validation import optional_text, require_choice, require_code, require_date

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _actor(row: dict[str, Any], field: str) -> str:
    return optional_text(_text(row, field), field=field, max_length=80)


def _unit_row(row: dict[str, Any]) -> tuple[Any, ...]:
    code = _canonical(row, "code", clean_code(_text(row, "code")))
    name = _canonical(row, "name", clean_name(_text(row, "name")))
    dimension = require_choice(_text(row, "dimension"), DIMENSIONS, field="dimension")
    num, den = _int(row, "factor_num"), _int(row, "factor_den")
    if clean_factor(num, den) != (num, den):
        raise ValidationError(f"unit {code} factor {num}/{den} is not reduced")
    check_reserved(code, dimension, num, den)
    status = require_choice(_text(row, "status"), STATUSES, field="status")
    description = _canonical(
        row, "description", clean_text(_text(row, "description"), field="description")
    )
    created = _required_timestamp(row, "created_at")
    updated = _required_timestamp(row, "updated_at")
    if updated < created:
        raise ValidationError(f"unit {code} was updated before it was created")
    retired_at = _opt_timestamp(row, "retired_at")
    retired_reason = _canonical(
        row, "retired_reason", clean_text(_text(row, "retired_reason"), field="retired_reason")
    )
    if (status == "retired") != bool(retired_at):
        raise ValidationError(f"unit {code} status and retired_at disagree")
    if status == "active" and retired_reason:
        raise ValidationError(f"unit {code} is active but carries a retired_reason")
    if retired_at and not created <= retired_at <= updated:
        raise ValidationError(f"unit {code} retired_at is outside its lifetime")
    if status == "retired" and code.lower() == BASE_CODES[dimension].lower():
        raise ValidationError(f"unit {code} is the {dimension} base unit and cannot be retired")
    return (
        code,
        name,
        dimension,
        num,
        den,
        status,
        description,
        created,
        _actor(row, "created_by"),
        updated,
        _actor(row, "updated_by"),
        retired_at,
        retired_reason,
    )


def import_units_of_measure(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _unit_row(row)
        code, dimension, num, den = values[0], values[2], values[3], values[4]
        existing = imp.conn.execute(
            "SELECT id, dimension, factor_num, factor_den FROM units_of_measure "
            "WHERE code = ? COLLATE NOCASE",
            (code,),
        ).fetchone()
        existing_id = int(existing["id"]) if existing is not None else None
        if existing is not None and (
            str(existing["dimension"]),
            int(existing["factor_num"]),
            int(existing["factor_den"]),
        ) != (dimension, num, den):
            raise ValidationError(
                f"unit {code} is already registered as "
                f"{existing['dimension']} {existing['factor_num']}/"
                f"{existing['factor_den']}; a unit definition is immutable "
                "and cannot be rewritten by a snapshot"
            )
        imp.upsert(
            "units_of_measure",
            code,
            existing_id,
            insert_sql=(
                "INSERT INTO units_of_measure (code, name, dimension, "
                "factor_num, factor_den, status, description, created_at, "
                "created_by, updated_at, updated_by, retired_at, "
                "retired_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE units_of_measure SET code = ?, name = ?, dimension = ?, "
                "factor_num = ?, factor_den = ?, status = ?, description = ?, "
                "created_at = ?, created_by = ?, updated_at = ?, "
                "updated_by = ?, retired_at = ?, retired_reason = ? WHERE id = ?"
            ),
            update_params=(*values, existing_id),
        )

    imp._each("units_of_measure", rows, handle)


def _holiday_row(imp: _Importer, row: dict[str, Any]) -> tuple[Any, ...]:
    day = require_date(_text(row, "holiday_date"), field="holiday date")
    if _text(row, "holiday_date") != day.isoformat():
        raise ValidationError(f"holiday_date {_text(row, 'holiday_date')!r} is not canonical")
    name = _canonical(row, "name", _clean_holiday_name(_text(row, "name")))
    raw_site = _text(row, "site_code")
    site_code = require_code(raw_site, field="site code") if raw_site else ""
    if raw_site != site_code:
        raise ValidationError(f"site_code {raw_site!r} is not canonical")
    if site_code:
        sites_exist = imp.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sites'"
        ).fetchone()
        if sites_exist is not None:
            found = imp.conn.execute("SELECT id FROM sites WHERE code = ?", (site_code,)).fetchone()
            if found is None:
                raise NotFoundError("site", site_code)
    note = optional_text(_text(row, "note"), field="holiday note", max_length=500)
    if _text(row, "note") != note:
        raise ValidationError(f"note {_text(row, 'note')!r} is not canonical")
    created = _required_timestamp(row, "created_at")
    updated = _required_timestamp(row, "updated_at")
    if updated < created:
        raise ValidationError(
            f"holiday {site_code or 'global'}/{day.isoformat()}/{name} "
            "was updated before it was created"
        )
    return (
        day.isoformat(),
        name,
        site_code,
        _flag(row, "recurring", default=0),
        note,
        created,
        _actor(row, "created_by"),
        updated,
        _actor(row, "updated_by"),
    )


def import_holidays(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _holiday_row(imp, row)
        day, name, site_code = values[0], values[1], values[2]
        label = f"{site_code or 'global'}/{day}/{name}"
        existing = imp.conn.execute(
            "SELECT id FROM holidays WHERE holiday_date = ? AND site_code = ? "
            "AND name = ? COLLATE NOCASE",
            (day, site_code, name),
        ).fetchone()
        existing_id = int(existing["id"]) if existing is not None else None
        imp.upsert(
            "holidays",
            label,
            existing_id,
            insert_sql=(
                "INSERT INTO holidays (holiday_date, name, site_code, "
                "recurring, note, created_at, created_by, updated_at, "
                "updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE holidays SET holiday_date = ?, name = ?, site_code = ?, "
                "recurring = ?, note = ?, created_at = ?, created_by = ?, "
                "updated_at = ?, updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing_id),
        )

    imp._each("holidays", rows, handle)
