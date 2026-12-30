"""Asset hold handlers for snapshot import (version 40).

A hold is named by its asset code and the moment it was
placed: releasing frees the asset, so a later hold for the
same asset is separate history a restore must keep. Row
shapes are judged canonical, exactly as the service stores
them -- an upper-case asset code, a known category and
severity, spacing-collapsed reason and notes free of hostile
or lookalike text, a canonical review date, and release
stamps that agree with the status and with the last update
-- so a restored hold fences (or does not fence) its asset
exactly as the source one did. A released hold is terminal:
an identical re-import converges, but import never rewrites
or resurrects one, while an active hold the source has since
released is released here under ``update``. An incoming
active hold must not leave the asset with two active holds,
the rule the service applies at placing. When the fixed-asset
register is present the asset must be real (a disposed asset
still restores its history); without the register the code
alone is recorded, as at placing.
"""

from __future__ import annotations

from frostline.assethold import (
    _CLEANERS,
    FIELDS,
    STATUSES,
)
from frostline.interchange_import_common import _require_register_asset
from frostline.interchange_import_holds import _category_severity_hold_importer

import_asset_holds = _category_severity_hold_importer(
    table="asset_holds",
    key_field="asset_code",
    code_label="asset code",
    fields=FIELDS,
    statuses=STATUSES,
    noun="asset hold",
    status_field="asset hold status",
    entity="asset",
    hold_name="hold",
    restore="holds",
    require_register=_require_register_asset,
    cleaners=_CLEANERS,
)
