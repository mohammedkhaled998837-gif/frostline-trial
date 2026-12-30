"""Temperature readings and the excursion engine they drive.

A reading outside the chamber band opens an excursion, further
out-of-band readings extend it, and the first reading back inside the
band stamps its end time. The engine itself lives in
:mod:`frostline.chambers_excursion_engine`, the
acknowledgement/resolution lifecycle and reporting in
:mod:`frostline.chambers_excursions`, reading queries in
:mod:`frostline.chambers_readings`, and all are re-exported here;
shared helpers live in :mod:`frostline.chambers_common`.

Two ordering rules protect the evidence. An exact duplicate reading
(same sensor, timestamp, and temperature) is idempotent, while the
same timestamp with a different temperature is a conflict. A backdated
out-of-band reading older than the sensor's latest known reading still
opens its excursion alert: late evidence is not buried by a newer
good reading. It never rewrites excursion state that later readings
already established -- but if it is outside the band it still raises
its own excursion, however late it arrives, to be acknowledged and
resolved with a note.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import (
    READING_SOURCES,
    Record,
    sensor_row,
)
from frostline.chambers_excursions import (
    acknowledge_excursion,
    excursion_report,
    get_excursion,
    list_excursions,
    resolve_excursion,
)
from frostline.chambers_readings import list_readings, reading_result, temperature_history
from frostline.errors import ConflictError, StateError
from frostline.sensorhold import refuse_if_sensor_held
from frostline.timeutil import now_ts, require_not_future
from frostline.validation import format_temp, require_choice, require_temp_milli

__all__ = [
    "acknowledge_excursion",
    "excursion_report",
    "get_excursion",
    "list_excursions",
    "list_readings",
    "record_reading",
    "resolve_excursion",
    "temperature_history",
]


def record_reading(
    conn: sqlite3.Connection,
    *,
    sensor_code: str,
    temp_milli: int,
    recorded_at: str | None = None,
    source: str = "manual",
    actor: str | None = None,
) -> Record:
    """Record one sensor reading and drive excursion state from it.

    Only active sensors may report; a faulty or retired probe producing
    numbers is exactly the evidence a cold chain must not trust. A
    sensor under an active hold is refused the same way, inside the
    transaction before any write.
    Readings are accepted while a chamber is in maintenance (monitoring
    continues and excursions still open), but not after it is
    decommissioned. The result carries ``excursion_action``: one of
    ``opened``, ``extended``, ``closed``, ``none``, ``historical``
    (backdated and in range, stored without touching excursion
    state), ``reopened`` (late evidence worsened a resolved
    excursion), or ``duplicate`` (exact repeat, nothing stored). A
    backdated reading outside the band reports ``opened`` or
    ``extended`` like a live one: late evidence is still an alert.
    """
    sensor = sensor_row(conn, sensor_code)
    if sensor["status"] != "active":
        raise StateError(
            f"sensor {sensor['code']} is {sensor['status']} and cannot record readings"
        )
    chamber = conn.execute(
        "SELECT * FROM chambers WHERE id = ?", (sensor["chamber_id"],)
    ).fetchone()
    if chamber is None:  # pragma: no cover - foreign key guarantees the row
        raise StateError(f"sensor {sensor['code']} has no chamber")
    if chamber["status"] == "decommissioned":
        raise StateError(f"chamber {chamber['code']} is decommissioned and cannot record readings")
    require_temp_milli(temp_milli)
    clean_source = require_choice(source, READING_SOURCES, field="reading source")
    recorded_text = (
        require_not_future(recorded_at, field="recorded at") if recorded_at else now_ts()
    )
    band_min, band_max = int(chamber["temp_min_milli"]), int(chamber["temp_max_milli"])
    direction, deviation = _deviation(temp_milli, band_min, band_max)

    with db_module.transaction(conn):
        refuse_if_sensor_held(conn, str(sensor["code"]))
        same_moment = conn.execute(
            "SELECT * FROM readings WHERE sensor_id = ? AND recorded_at = ?",
            (sensor["id"], recorded_text),
        ).fetchone()
        if same_moment is not None:
            if int(same_moment["temp_milli"]) != temp_milli:
                raise ConflictError(
                    f"sensor {sensor['code']} already has a reading of "
                    f"{format_temp(int(same_moment['temp_milli']))} at {recorded_text}; "
                    f"refusing a conflicting {format_temp(temp_milli)}"
                )
            return reading_result(
                conn,
                int(same_moment["id"]),
                duplicate=True,
                excursion_id=None,
                excursion_action="duplicate",
            )
        latest = conn.execute(
            "SELECT MAX(recorded_at) AS latest FROM readings WHERE sensor_id = ?",
            (sensor["id"],),
        ).fetchone()
        historical = (
            latest is not None
            and latest["latest"] is not None
            and recorded_text < str(latest["latest"])
        )
        cursor = conn.execute(
            "INSERT INTO readings (sensor_id, recorded_at, temp_milli, source) VALUES (?, ?, ?, ?)",
            (sensor["id"], recorded_text, temp_milli, clean_source),
        )
        reading_id = int(cursor.lastrowid or 0)
        audit.record(
            conn,
            actor,
            "reading.record",
            "reading",
            reading_id,
            {
                "sensor_code": str(sensor["code"]),
                "temp_milli": temp_milli,
                "recorded_at": recorded_text,
                "source": clean_source,
                "historical": historical,
            },
        )
        # One reading record and one result shape for every path:
        # only how the excursion state is reconciled differs between
        # a late in-range reading, a late out-of-band reading, and a
        # reading that arrives in order.
        reading = _Reading(
            chamber=chamber,
            sensor=sensor,
            direction=direction,
            deviation=deviation,
            temp_milli=temp_milli,
            recorded_at=recorded_text,
            actor=actor,
        )
        if historical and not direction:
            excursion_id = reconcile_return_to_range(
                conn,
                chamber=chamber,
                sensor=sensor,
                recorded_at=recorded_text,
                actor=actor,
            )
            action = "closed" if excursion_id is not None else "historical"
        elif historical:
            excursion_id, action = reconcile_out_of_band(conn, reading)
        else:
            excursion_id, action = _apply_to_excursions(conn, reading)
        return reading_result(
            conn,
            reading_id,
            duplicate=False,
            excursion_id=excursion_id,
            excursion_action=action,
        )


from frostline.chambers_excursion_engine import (  # noqa: E402
    _apply_to_excursions,
    _audit_excursion,  # noqa: F401
    _close_excursion,  # noqa: F401
    _deviation,
    _excursion_grade,  # noqa: F401
    _extend_excursion,  # noqa: F401
    _ongoing_excursion,  # noqa: F401
    _open_excursion,  # noqa: F401
    _Reading,
    reconcile_out_of_band,
    reconcile_return_to_range,
)
