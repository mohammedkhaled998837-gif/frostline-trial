"""Container hold handlers for snapshot import (version 43).

A hold is named by its container plate and the moment it was
placed: releasing frees the box, so a later hold for the same
container is separate history a restore must keep. Row shapes
are judged canonical, exactly as the service stores them -- an
upper-case plate, a known category and severity,
spacing-collapsed reason and notes free of hostile or
lookalike text, a canonical review date, and release stamps
that agree with the status and with the last update -- so a
restored hold fences (or does not fence) its container exactly
as the source one did. A released hold is terminal: an
identical re-import converges, but import never rewrites or
resurrects one, while an active hold the source has since
released is released here under ``update``. An incoming
active hold must not leave the container with two active
holds, the rule the service applies at placing. When the
yard register is present the plate must name a real container
(a retired container still restores its history, and a plate
registered as a trailer is not a container at all); without
the register the plate alone is recorded, as at placing. Yard
equipment keys by plate rather than code and the judgement
must read the equipment kind, so the register requirement
lives here instead of with the code-keyed registers.
"""

from __future__ import annotations

from typing import Any

from frostline.containerhold import _CLEANERS, CONTAINER_KINDS, FIELDS, STATUSES
from frostline.errors import ValidationError
from frostline.interchange_import_holds import _category_severity_hold_importer
from frostline.schema_common import tables_present


def _require_register_container(imp: Any, plate: str, *, noun: str, restore: str) -> None:
    """When the yard register exists, the plate must name a container.

    Without the register the plate alone records, as at
    placing; a retired container still restores its holds, so
    only absence, duplicate identity, and a plate registered
    as other equipment refuse.
    """
    if not tables_present(imp.conn, ("yard_vehicles",)):
        return
    rows = imp.conn.execute(
        "SELECT plate, kind FROM yard_vehicles WHERE plate = ? COLLATE NOCASE",
        (plate,),
    ).fetchall()
    if not rows:
        raise ValidationError(
            f"{noun} names container {plate}, which is not in the yard "
            f"register; restore the container before its {restore}"
        )
    if len(rows) > 1:
        raise ValidationError(f"container {plate} is incoherent: duplicate identity rows")
    if rows[0]["kind"] not in CONTAINER_KINDS:
        raise ValidationError(
            f"{noun} names {plate}, which is registered as a "
            f"{rows[0]['kind']}, not a container; container holds fence boxes"
        )


import_container_holds = _category_severity_hold_importer(
    table="container_holds",
    key_field="container_plate",
    code_label="container plate",
    fields=FIELDS,
    statuses=STATUSES,
    noun="container hold",
    status_field="container hold status",
    entity="container",
    hold_name="cargo hold",
    restore="holds",
    require_register=_require_register_container,
    cleaners=_CLEANERS,
)
