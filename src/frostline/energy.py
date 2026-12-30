"""Energy meters, cumulative readings, and period consumption.

A meter measures one chamber or one whole site. Readings are the
cumulative dial value in exact integer milli-kWh, so consumption
over a period is integer subtraction of dial values, never a float
estimate. Three reading kinds keep that subtraction honest when the
physical meter changes underneath the registry code:

* ``normal`` — the dial only moves forward; a value below the
  previous reading (or above the next normal reading, when a reading
  is backdated) is rejected instead of silently going negative.
* ``reset`` / ``replacement`` — the dial was reset to zero or the
  meter was swapped. The reading establishes a new baseline and
  contributes no consumption itself: record the old dial's final
  value as a ``normal`` reading first, then the new dial's starting
  value as ``reset``/``replacement``, and later readings diff
  against the new baseline. Consumption between the last old reading
  and an unrecorded reset is unmetered by construction and is never
  invented.

Consumption for a date period uses the last reading at or before
the period start as its baseline and sums every segment up to the
last reading inside the period (a reading exactly at the midnight
after the period end counts as the closing boundary). When no
baseline exists, the first in-period reading becomes the baseline
and the result is flagged partial with its real coverage window,
so an allocation built on it can say so instead of pretending the
whole period was metered. ``complete`` means a baseline at or
before the start and a reading on the period-end date (or at the
closing midnight).
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.energy_schema import require_energy_schema
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.sites_common import linked_id
from frostline.timeutil import format_date, now_ts, today_utc
from frostline.validation import optional_date, optional_text, require_code, require_text

Connection = sqlite3.Connection
Record = dict[str, Any]

READING_KINDS = ("normal", "reset", "replacement")


# Full-action form stays for readings; meter mutations use the suffix form.
def _audit(
    conn: Connection, actor: str | None, action: str, entity_id: object, detail: Record
) -> None:
    audit.record(conn, actor, action, "energy_meter", entity_id, detail)


_meter_audit = audit.entity_recorder("energy_meter", "energy.meter")


def create_meter(
    conn: Connection,
    *,
    code: str,
    name: str,
    chamber_code: str | None = None,
    site_code: str | None = None,
    serial_number: str = "",
    installed_on: str | None = None,
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Register a meter against exactly one chamber or one site."""
    require_energy_schema(conn)
    normalized = require_code(code, field="meter code")
    clean_name = require_text(name, field="meter name")
    if bool(chamber_code and chamber_code.strip()) == bool(site_code and site_code.strip()):
        raise ValidationError("a meter needs exactly one of chamber or site")
    installed = optional_date(installed_on, field="installed on")
    with db_module.transaction(conn):
        chamber_id = linked_id(conn, chamber_code, "chambers", "chamber", "decommissioned")
        site_id = linked_id(conn, site_code, "sites", "site", "closed")
        existing = conn.execute(
            "SELECT id FROM energy_meters WHERE code = ?", (normalized,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"meter code {normalized} already exists")
        cursor = conn.execute(
            "INSERT INTO energy_meters (code, name, chamber_id, site_id, status, "
            "serial_number, installed_on, note, created_at) "
            "VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?)",
            (
                normalized,
                clean_name,
                chamber_id,
                site_id,
                optional_text(serial_number, field="serial number", max_length=100),
                installed,
                optional_text(note, field="note"),
                now_ts(),
            ),
        )
        _meter_audit(
            conn,
            actor,
            "create",
            int(cursor.lastrowid or 0),
            {"code": normalized, "chamber": chamber_code, "site": site_code},
        )
    return get_meter(conn, normalized)


def retire_meter(
    conn: Connection, code: str, *, retired_on: str | None = None, actor: str | None = None
) -> Record:
    """Retire a meter; record its final reading before retiring."""
    require_energy_schema(conn)
    retired = optional_date(retired_on, field="retired on") or format_date(today_utc())
    with db_module.transaction(conn):
        row = meter_row(conn, code)
        if row["status"] == "retired":
            raise StateError(f"meter {row['code']} is already retired")
        installed = str(row["installed_on"])
        if installed and retired < installed:
            raise ValidationError("retired on must not be before the installed date")
        conn.execute(
            "UPDATE energy_meters SET status = 'retired', retired_on = ? WHERE id = ?",
            (retired, int(row["id"])),
        )
        _meter_audit(
            conn, actor, "retire", int(row["id"]), {"code": str(row["code"]), "retired_on": retired}
        )
    return get_meter(conn, code)


# Dial-value helpers live in ``energy_values`` (split for size);
# re-exported here so callers see one energy module. Imported before
# ``energy_readings``, which reads them from this module.
from frostline.energy_values import (  # noqa: E402, I001
    MAX_PERIOD_DAYS,
    format_kwh,
    parse_kwh_milli,
    parse_period,
)

# Meter lookup and listing live in ``energy_meters`` (split for
# size); re-exported here so callers see one energy module. The
# registry writers above read ``get_meter``/``meter_row`` back from
# this namespace at call time, and ``energy_readings`` below reads
# ``_limit``/``meter_row`` from here, so this import must stay
# before it.
from frostline.energy_meters import (  # noqa: E402
    MAX_LIMIT,
    METER_STATUSES,
    get_meter,
    list_meters,
    meter_dict,
    meter_row,
)
from frostline.energy_meters import _METER_SELECT as _METER_SELECT  # noqa: E402, PLC0414
from frostline.energy_meters import _limit as _limit  # noqa: E402, PLC0414
from frostline.energy_readings import (  # noqa: E402
    consumption_between,
    list_readings,
    meter_consumption,
    meter_readings,
    record_reading,
)

__all__ = [
    "MAX_LIMIT",
    "MAX_PERIOD_DAYS",
    "METER_STATUSES",
    "READING_KINDS",
    "Connection",
    "Record",
    "consumption_between",
    "create_meter",
    "format_kwh",
    "get_meter",
    "list_meters",
    "list_readings",
    "meter_consumption",
    "meter_dict",
    "meter_readings",
    "meter_row",
    "parse_kwh_milli",
    "parse_period",
    "record_reading",
    "retire_meter",
]
