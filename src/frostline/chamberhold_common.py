"""Cleaning and presentation for chamber access holds.

The canonical shapes of one hold row -- categories, field
order, and the cleaners every door judges wording and the
review date through -- live here so the service
and the snapshot importer spell the same judgements once. Stored
rows are judged fail-closed before they are shown: canonical
chamber code, category, severity, reason, note, review date,
actors, and stamps, with the release stamps agreeing with the
last update.
"""

from __future__ import annotations

from frostline.holds_common import hold_cleaners, hold_fields

CATEGORIES: tuple[str, ...] = (
    "safety",
    "maintenance",
    "contamination",
    "security",
    "calibration",
    "other",
)
FIELDS = hold_fields("chamber_code", "category", "severity", "reason", "note", "review_by")

_CLEANERS = hold_cleaners(
    label="chamber hold",
    incoherent_label="chamber access hold",
    categories=CATEGORIES,
    code_field="chamber_code",
    code_label="chamber code",
    fields=FIELDS,
)
