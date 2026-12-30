"""Sensor hold handlers for snapshot import (version 37).

A hold is named by its sensor code and the moment it was
placed: releasing frees the sensor, so a later hold for the
same sensor is separate history a restore must keep. Row
shapes are judged canonical, exactly as the service stores
them -- an upper-case sensor code, a known category and
severity, spacing-collapsed reason and notes free of hostile
or lookalike text, a canonical review date, and release
stamps that agree with the status and with the last update
-- so a restored hold fences (or does not fence) its sensor
exactly as the source one did. A released hold is terminal:
an identical re-import converges, but import never rewrites
or resurrects one, while an active hold the source has since
released is released here under ``update``. An incoming
active hold must not leave the sensor with two active holds,
the rule the service applies at placing. When the sensor
register is present the sensor must be real (a retired sensor
still restores its history); without the register the code
alone is recorded, as at placing.
"""

from __future__ import annotations

from frostline.holds_common import STATUSES
from frostline.interchange_import_common import _require_register_sensor
from frostline.interchange_import_holds import _category_severity_hold_importer
from frostline.sensorhold_common import _CLEANERS, FIELDS

import_sensor_holds = _category_severity_hold_importer(
    table="sensor_holds",
    key_field="sensor_code",
    code_label="sensor code",
    fields=FIELDS,
    statuses=STATUSES,
    noun="sensor hold",
    status_field="sensor hold status",
    entity="sensor",
    hold_name="hold",
    restore="holds",
    require_register=_require_register_sensor,
    cleaners=_CLEANERS,
)
