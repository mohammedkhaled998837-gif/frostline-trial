"""Vehicle hold handlers for snapshot import (version 41).

A hold is named by its vehicle plate and the moment it was
placed: releasing frees the vehicle, so a later hold for the
same vehicle is separate history a restore must keep. Row
shapes are judged canonical, exactly as the service stores
them -- an upper-case plate, a known category and severity,
spacing-collapsed reason and notes free of hostile or
lookalike text, a canonical review date, and release stamps
that agree with the status and with the last update -- so a
restored hold fences (or does not fence) its vehicle exactly
as the source one did. A released hold is terminal: an
identical re-import converges, but import never rewrites or
resurrects one, while an active hold the source has since
released is released here under ``update``. An incoming
active hold must not leave the vehicle with two active
holds, the rule the service applies at placing. When the
yard register is present the vehicle must be real (a retired
vehicle still restores its history); without the register
the plate alone is recorded, as at placing. Yard vehicles
key by plate rather than code, so the register requirement
lives here instead of with the code-keyed registers.
"""

from __future__ import annotations

from typing import Any

from frostline.errors import ValidationError
from frostline.interchange_import_holds import _category_severity_hold_importer
from frostline.schema_common import tables_present
from frostline.vehiclehold import _CLEANERS, FIELDS, STATUSES


def _require_register_vehicle(imp: Any, plate: str, *, noun: str, restore: str) -> None:
    """When the yard register exists, the vehicle must be real.

    Without the register the plate alone records, as at
    placing; a retired vehicle still restores its holds, so
    only absence and duplicate identity refuse.
    """
    if not tables_present(imp.conn, ("yard_vehicles",)):
        return
    rows = imp.conn.execute(
        "SELECT plate FROM yard_vehicles WHERE plate = ? COLLATE NOCASE",
        (plate,),
    ).fetchall()
    if not rows:
        raise ValidationError(
            f"{noun} names vehicle {plate}, which is not in the vehicle "
            f"register; restore the vehicle before its {restore}"
        )
    if len(rows) > 1:
        raise ValidationError(f"vehicle {plate} is incoherent: duplicate identity rows")


import_vehicle_holds = _category_severity_hold_importer(
    table="vehicle_holds",
    key_field="vehicle_plate",
    code_label="vehicle plate",
    fields=FIELDS,
    statuses=STATUSES,
    noun="vehicle hold",
    status_field="vehicle hold status",
    entity="vehicle",
    hold_name="roadworthiness hold",
    restore="holds",
    require_register=_require_register_vehicle,
    cleaners=_CLEANERS,
)
