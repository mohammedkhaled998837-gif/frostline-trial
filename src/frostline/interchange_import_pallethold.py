"""Pallet hold handlers for snapshot import (version 42).

A hold is named by its pallet type code and the moment it was
placed: releasing frees the pool, so a later hold for the
same type is separate history a restore must keep. Row shapes
are judged canonical, exactly as the service stores them --
an upper-case pallet code, a known category and severity,
spacing-collapsed reason and notes free of hostile or
lookalike text, a canonical review date, and release stamps
that agree with the status and with the last update -- so a
restored hold fences (or does not fence) its pool exactly as
the source one did. A released hold is terminal: an identical
re-import converges, but import never rewrites or resurrects
one, while an active hold the source has since released is
released here under ``update``. An incoming active hold must
not leave the type with two active holds, the rule the
service applies at placing. When the pallet-type register is
present the type must be real (a retired type still restores
its history); without the register the code alone is
recorded, as at placing.
"""

from __future__ import annotations

from frostline.interchange_import_common import _require_register_pallet
from frostline.interchange_import_holds import _category_severity_hold_importer
from frostline.pallethold import _CLEANERS, FIELDS, STATUSES

import_pallet_holds = _category_severity_hold_importer(
    table="pallet_holds",
    key_field="pallet_code",
    code_label="pallet code",
    fields=FIELDS,
    statuses=STATUSES,
    noun="pallet hold",
    status_field="pallet hold status",
    entity="pallet type",
    hold_name="pool hold",
    restore="holds",
    require_register=_require_register_pallet,
    cleaners=_CLEANERS,
)
