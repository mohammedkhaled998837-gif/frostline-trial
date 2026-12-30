"""Checklist item validation and insertion.

The item half of :mod:`frostline.quality_checklists`: judging one
item specification (a yes/no look or a numeric measurement against
an integer milli-unit range) and writing the validated item row.
Template creation and appending stay in the parent module, which
re-exports these helpers so existing imports keep working.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any

from frostline.errors import ValidationError
from frostline.quality_common import CHECK_TYPES, SEVERITIES
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_choice, require_text


def _validate_item(spec: Mapping[str, Any]) -> dict[str, Any]:
    prompt = require_text(str(spec.get("prompt", "")), field="item prompt", max_length=300)
    check_type = require_choice(
        str(spec.get("check_type", "boolean")), CHECK_TYPES, field="check type"
    )
    raw_severity = spec.get("severity_on_fail")
    if raw_severity is None or not str(raw_severity).strip():
        raise ValidationError(
            "severity_on_fail is required: choose a site-defined severity "
            f"({', '.join(SEVERITIES)}); no default is assumed"
        )
    severity = require_choice(str(raw_severity), SEVERITIES, field="severity on fail")
    unit = optional_text(
        str(spec["unit"]) if spec.get("unit") is not None else None,
        field="item unit",
        max_length=20,
    )
    min_milli, max_milli = spec.get("min_milli"), spec.get("max_milli")
    for label, bound in (("minimum", min_milli), ("maximum", max_milli)):
        if bound is not None and (isinstance(bound, bool) or not isinstance(bound, int)):
            raise ValidationError(f"item {label} must be integer milli-units, got {bound!r}")
    if check_type == "boolean" and (min_milli is not None or max_milli is not None):
        raise ValidationError(f"boolean item {prompt!r} cannot carry a numeric range")
    if check_type == "numeric" and min_milli is None and max_milli is None:
        raise ValidationError(
            f"numeric item {prompt!r} needs a minimum, a maximum, or both to judge against"
        )
    if min_milli is not None and max_milli is not None and min_milli > max_milli:
        raise ValidationError(f"item {prompt!r} minimum {min_milli} exceeds maximum {max_milli}")
    required = spec.get("required", True)
    if not isinstance(required, bool):
        raise ValidationError(f"item required flag must be true or false, got {required!r}")
    return {
        "prompt": prompt,
        "check_type": check_type,
        "min_milli": min_milli,
        "max_milli": max_milli,
        "unit": unit,
        "severity_on_fail": severity,
        "required": 1 if required else 0,
    }


def _insert_item(
    conn: sqlite3.Connection, checklist_id: int, position: int, item: dict[str, Any]
) -> int:
    cursor = conn.execute(
        "INSERT INTO quality_checklist_items (checklist_id, position, prompt, check_type, "
        "min_milli, max_milli, unit, severity_on_fail, required, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            checklist_id,
            position,
            item["prompt"],
            item["check_type"],
            item["min_milli"],
            item["max_milli"],
            item["unit"],
            item["severity_on_fail"],
            item["required"],
            now_ts(),
        ),
    )
    return int(cursor.lastrowid or 0)
