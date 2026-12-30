"""Dock door access hold handlers for snapshot import (version 36).

A hold is named by its door code and the moment it was placed:
releasing frees the door, so a later hold for the same door is
separate history a restore must keep. Row shapes are judged
canonical, exactly as the service stores them -- an upper-case
door code, a known category and severity, spacing-collapsed
reason and notes free of hostile or lookalike text, a canonical
review date, and release stamps that agree with the status and
with the last update -- so a restored hold fences (or does not
fence) its door exactly as the source one did. A released hold
is terminal: an identical re-import converges, but import never
rewrites or resurrects one, while an active hold the source has
since released is released here under ``update``. An incoming
active hold must not leave the door with two active holds, the
rule the service applies at placing. When the door register is
present the door must be real (a retired door still restores
its history); without the register the code alone is recorded,
as at placing.
"""

from __future__ import annotations

from frostline.doorhold import STATUSES
from frostline.doorhold_register import (
    _CLEANERS,
    FIELDS,
)
from frostline.interchange_import_common import _require_register_door
from frostline.interchange_import_holds import _category_severity_hold_importer

import_dock_door_holds = _category_severity_hold_importer(
    table="dock_door_holds",
    key_field="door_code",
    code_label="door code",
    fields=FIELDS,
    statuses=STATUSES,
    noun="dock door access hold",
    status_field="door hold status",
    entity="dock door",
    hold_name="access hold",
    restore="access holds",
    require_register=_require_register_door,
    cleaners=_CLEANERS,
)
