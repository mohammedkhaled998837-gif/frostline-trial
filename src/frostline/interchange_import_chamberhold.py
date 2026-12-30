"""Chamber access hold handlers for snapshot import (version 35).

A hold is named by its chamber code and the moment it was
placed: releasing frees the chamber, so a later hold for the
same chamber is separate history a restore must keep. Row
shapes are judged canonical, exactly as the service stores
them -- an upper-case chamber code, a known category and
severity, spacing-collapsed reason and notes free of hostile
or lookalike text, a canonical review date, and release stamps
that agree with the status and with the last update -- so a
restored hold fences (or does not fence) its chamber exactly
as the source one did. A released hold is terminal: an
identical re-import converges, but import never rewrites or
resurrects one, while an active hold the source has since
released is released here under ``update``. An incoming active
hold must not leave the chamber with two active holds, the
rule the service applies at placing. When the chamber
register is present the chamber must be real (a decommissioned
chamber still restores its history); without the register
the code alone is recorded, as at placing.
"""

from __future__ import annotations

from frostline.chamberhold_common import _CLEANERS, FIELDS
from frostline.holds_common import STATUSES
from frostline.interchange_import_common import _require_register_chamber
from frostline.interchange_import_holds import _category_severity_hold_importer

import_chamber_access_holds = _category_severity_hold_importer(
    table="chamber_access_holds",
    key_field="chamber_code",
    code_label="chamber code",
    fields=FIELDS,
    statuses=STATUSES,
    noun="chamber access hold",
    status_field="chamber hold status",
    entity="chamber",
    hold_name="access hold",
    restore="access holds",
    require_register=_require_register_chamber,
    cleaners=_CLEANERS,
)
