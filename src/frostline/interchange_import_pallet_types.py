"""Pallet type handler for snapshot import (format version 4).

Types are keyed by code. A retired type is terminal, and whether a
type is exchangeable is fixed at creation: snapshot import never
flips it. Split out of
:mod:`frostline.interchange_import_pallets`, which re-exports the
handler so existing imports keep working.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import StateError, ValidationError
from frostline.interchange_import_common import (
    _flag,
    _guard_terminal,
    _int,
    _opt_timestamp,
    _text,
    _timestamp,
)
from frostline.pallets_common import TYPE_STATUSES
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_pallet_types(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "deposit_cents", "exchangeable", "status", "note", "retired_at")

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="pallet type code")
        deposit = require_non_negative_int(_int(row, "deposit_cents"), field="deposit_cents")
        exchangeable = _flag(row, "exchangeable")
        if deposit and not exchangeable:
            raise ValidationError(
                f"pallet type {code}: a non-exchangeable pallet type cannot carry a deposit"
            )
        status = require_choice(
            _text(row, "status", default="active"), TYPE_STATUSES, field="status"
        )
        retired_at = _opt_timestamp(row, "retired_at")
        if status == "retired" and not retired_at:
            raise ValidationError(f"pallet type {code} is retired but has no retired_at")
        if status == "active" and retired_at:
            raise ValidationError(f"pallet type {code} is active but carries a retired_at")
        values = (
            require_text(_text(row, "name"), field="name"),
            deposit,
            exchangeable,
            status,
            optional_text(_text(row, "note"), field="note"),
            retired_at,
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM pallet_types WHERE code = ?", (code,)
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None

        def before_update() -> None:
            _guard_terminal(
                existing_row,
                label=f"pallet type {code}",
                terminal_statuses=("retired",),
                fields=fields,
                incoming=values,
            )
            if existing_row is not None and int(existing_row["exchangeable"]) != exchangeable:
                raise StateError(
                    f"pallet type {code}: exchangeable is fixed at creation "
                    "and cannot be flipped by snapshot import"
                )

        imp.upsert(
            "pallet_types",
            code,
            existing,
            insert_sql=(
                "INSERT INTO pallet_types (code, name, deposit_cents, "
                "exchangeable, status, note, created_at, retired_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(
                code,
                values[0],
                values[1],
                values[2],
                values[3],
                values[4],
                _timestamp(row, "created_at"),
                values[5],
            ),
            update_sql=(
                "UPDATE pallet_types SET name = ?, deposit_cents = ?, "
                "exchangeable = ?, status = ?, note = ?, retired_at = ? "
                "WHERE id = ?"
            ),
            update_params=(*values, existing),
            before_update=before_update,
        )

    imp._each("pallet_types", rows, handle)
