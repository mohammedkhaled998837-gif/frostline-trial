"""Location hold handlers for snapshot import (version 39).

A hold is named by its location code and the moment it was
placed: releasing frees the location, so a later hold for the
same location is separate history a restore must keep. Row
shapes are judged canonical, exactly as the service stores
them -- an upper-case location code, a known category and
severity, spacing-collapsed reason and notes free of hostile
or lookalike text, a canonical review date, and release
stamps that agree with the status and with the last update
-- so a restored hold fences (or does not fence) its location
exactly as the source one did. A released hold is terminal:
an identical re-import converges, but import never rewrites
or resurrects one, while an active hold the source has since
released is released here under ``update``. An incoming
active hold must not leave the location with two active
holds, the rule the service applies at placing. When the
location register is present the location must be real (a
decommissioned location still restores its history); without
the register the code alone is recorded, as at placing.
"""

from __future__ import annotations

from frostline.interchange_import_common import _require_register_location
from frostline.interchange_import_holds import _category_severity_hold_importer
from frostline.locationhold import (
    _CLEANERS,
    FIELDS,
    STATUSES,
)

import_location_holds = _category_severity_hold_importer(
    table="location_holds",
    key_field="location_code",
    code_label="location code",
    fields=FIELDS,
    statuses=STATUSES,
    noun="location hold",
    status_field="location hold status",
    entity="location",
    hold_name="hold",
    restore="holds",
    require_register=_require_register_location,
    cleaners=_CLEANERS,
)
