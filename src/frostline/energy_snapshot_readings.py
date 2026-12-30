"""Meter-reading handler for snapshot import (format version 3).

Readings have no code of their own, so they are keyed by meter code
plus read timestamp. A retired meter is terminal: an identical
re-import converges, any rewrite is refused, and new readings cannot
be added to a retired meter this import did not itself create
(restoring finished history into a fresh database still works,
because the meter arrives in the same document). Readings keep the
service layer's monotonic-dial rule against their neighbours, on
insert and on update alike, so an imported set can never leave a
meter's dial running backwards. Re-exported from
``interchange_import_energy`` so handler discovery is unchanged.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import _int, _text, _timestamp
from frostline.timeutil import require_not_future
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_READING_KINDS = ("normal", "reset", "replacement")


def _guard_monotonic(
    imp: _Importer,
    *,
    meter_id: int,
    meter_code: str,
    read_at: str,
    cumulative: int,
    kind: str,
    exclude_id: int | None,
) -> None:
    """The dial rule from ``energy.record_reading``, against neighbours.

    A normal reading may not sit below its predecessor, and may not
    sit above a following normal reading; reset/replacement readings
    establish a new baseline and are exempt as the incoming row.
    """
    previous = imp.conn.execute(
        "SELECT * FROM energy_meter_readings WHERE meter_id = ? AND read_at < ? "
        "AND id IS NOT ? ORDER BY read_at DESC, id DESC LIMIT 1",
        (meter_id, read_at, exclude_id),
    ).fetchone()
    following = imp.conn.execute(
        "SELECT * FROM energy_meter_readings WHERE meter_id = ? AND read_at > ? "
        "AND id IS NOT ? ORDER BY read_at ASC, id ASC LIMIT 1",
        (meter_id, read_at, exclude_id),
    ).fetchone()
    if (
        kind == "normal"
        and previous is not None
        and cumulative < int(previous["cumulative_milli_kwh"])
    ):
        raise ValidationError(
            f"meter {meter_code} reading at {read_at} is below the previous "
            f"reading at {previous['read_at']}; a normal dial reading cannot "
            "run backwards (use kind reset or replacement)"
        )
    if (
        following is not None
        and following["reading_kind"] == "normal"
        and int(following["cumulative_milli_kwh"]) < cumulative
    ):
        raise ValidationError(
            f"meter {meter_code} reading at {read_at} is above the next "
            f"reading at {following['read_at']}; a normal dial reading "
            "cannot run backwards"
        )


def import_energy_meter_readings(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        meter_code = require_code(_text(row, "meter_code"), field="meter_code")
        meter = imp.conn.execute(
            "SELECT * FROM energy_meters WHERE code = ?", (meter_code,)
        ).fetchone()
        if meter is None:
            raise NotFoundError("energy meter", meter_code)
        read_at = require_not_future(_text(row, "read_at"), field="read_at")
        cumulative = require_non_negative_int(
            _int(row, "cumulative_milli_kwh"), field="cumulative_milli_kwh"
        )
        kind = require_choice(
            _text(row, "reading_kind", default="normal"), _READING_KINDS, field="reading_kind"
        )
        values = (
            cumulative,
            kind,
            optional_text(_text(row, "note"), field="note"),
            actor_name(_text(row, "actor", default="operator")),
        )
        meter_id = int(meter["id"])
        existing_row = imp.conn.execute(
            "SELECT * FROM energy_meter_readings WHERE meter_id = ? AND read_at = ?",
            (meter_id, read_at),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        retired = str(meter["status"]) == "retired" and not imp.was_created(
            "energy_meters", meter_code
        )
        if existing is None:
            if retired:
                raise StateError(f"meter {meter_code} is retired; readings cannot be added")
            _guard_monotonic(
                imp,
                meter_id=meter_id,
                meter_code=meter_code,
                read_at=read_at,
                cumulative=cumulative,
                kind=kind,
                exclude_id=None,
            )

        def before_update() -> None:
            current = (
                int(existing_row["cumulative_milli_kwh"]),
                str(existing_row["reading_kind"]),
                str(existing_row["note"]),
                str(existing_row["actor"]),
            )
            if retired and values != current:
                raise StateError(f"meter {meter_code} is retired; its readings cannot be rewritten")
            _guard_monotonic(
                imp,
                meter_id=meter_id,
                meter_code=meter_code,
                read_at=read_at,
                cumulative=cumulative,
                kind=kind,
                exclude_id=existing,
            )

        imp.upsert(
            "energy_meter_readings",
            f"{meter_code}@{read_at}@{kind}",
            existing,
            insert_sql=(
                "INSERT INTO energy_meter_readings (meter_id, read_at, "
                "cumulative_milli_kwh, reading_kind, note, actor, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(meter_id, read_at, *values, _timestamp(row, "created_at")),
            update_sql=(
                "UPDATE energy_meter_readings SET cumulative_milli_kwh = ?, "
                "reading_kind = ?, note = ?, actor = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
            before_update=before_update,
        )

    imp._each("energy_meter_readings", rows, handle)
