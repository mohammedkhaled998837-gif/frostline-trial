"""Cleaning and presentation for sensor holds.

The canonical shapes of one hold row -- categories, field
order, and the cleaners every door judges wording and the
review date through -- live here so the service
and the snapshot importer spell the same judgements once. Stored
rows are judged fail-closed before they are shown: canonical
sensor code, category, severity, reason, note, review date,
actors, and stamps, with the release stamps agreeing with the
last update.
"""

from __future__ import annotations

from frostline.holds_common import hold_cleaners, hold_fields

CATEGORIES: tuple[str, ...] = (
    "calibration",
    "drift",
    "damage",
    "communication",
    "power",
    "other",
)
FIELDS = hold_fields("sensor_code", "category", "severity", "reason", "note", "review_by")

_CLEANERS = hold_cleaners(
    label="sensor hold",
    incoherent_label="sensor hold",
    categories=CATEGORIES,
    code_field="sensor_code",
    code_label="sensor code",
    fields=FIELDS,
)
