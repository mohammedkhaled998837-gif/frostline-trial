"""Strict validation and JSON loading of operator alert rules.

Split out of :mod:`frostline.monitoring_alerts` (which owns breach
evaluation against current sensor state); the public names are
re-exported there so callers see one alert module. Rules are
validated strictly: unknown keys, wrong types, and duplicate names
are rejected, because a silently ignored typo in an alert rule is a
missed incident.
"""

from __future__ import annotations

import json
from typing import Any

from frostline.chambers import CHAMBER_KINDS, SEVERITIES
from frostline.errors import ValidationError
from frostline.monitoring import Record
from frostline.validation import require_choice, require_code

_RULE_KEYS = {
    "name",
    "chamber_code",
    "chamber_kind",
    "deviation_milli",
    "sustained_minutes",
    "severity_floor",
    "direction",
}
_DIRECTIONS = ("above", "below", "any")


def _optional_choice(rule: dict[str, Any], key: str, choices: tuple[str, ...], label: str) -> Any:
    value = rule.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{label}: {key} must be a string")
    return require_choice(value, choices, field=key.replace("_", " "))


def _validate_rule(rule: Any, index: int) -> Record:
    label = f"alert rule {index + 1}"
    if not isinstance(rule, dict):
        raise ValidationError(f"{label} must be an object, got {type(rule).__name__}")
    unknown = sorted(set(rule) - _RULE_KEYS)
    if unknown:
        raise ValidationError(f"{label} has unknown keys: {', '.join(unknown)}")
    name = rule.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValidationError(f"{label} needs a non-empty name")
    label = f"alert rule {name.strip()!r}"
    deviation = rule.get("deviation_milli")
    if isinstance(deviation, bool) or not isinstance(deviation, int) or deviation <= 0:
        raise ValidationError(f"{label}: deviation_milli must be a positive integer")
    sustained = rule.get("sustained_minutes", 0)
    if isinstance(sustained, bool) or not isinstance(sustained, int) or sustained < 0:
        raise ValidationError(f"{label}: sustained_minutes must be a non-negative integer")
    chamber_code = rule.get("chamber_code")
    if chamber_code is not None:
        if not isinstance(chamber_code, str):
            raise ValidationError(f"{label}: chamber_code must be a string")
        chamber_code = require_code(chamber_code, field="chamber code")
    chamber_kind = _optional_choice(rule, "chamber_kind", CHAMBER_KINDS, label)
    if chamber_code is not None and chamber_kind is not None:
        raise ValidationError(f"{label}: pass chamber_code or chamber_kind, not both")
    direction = rule.get("direction", "any")
    if not isinstance(direction, str):
        raise ValidationError(f"{label}: direction must be a string")
    return {
        "name": name.strip(),
        "chamber_code": chamber_code,
        "chamber_kind": chamber_kind,
        "deviation_milli": deviation,
        "sustained_minutes": sustained,
        "severity_floor": _optional_choice(rule, "severity_floor", SEVERITIES, label),
        "direction": require_choice(direction, _DIRECTIONS, field="direction"),
    }


def validate_alert_rules(rules: Any) -> list[Record]:
    """Validate an alert ruleset strictly and return normalized rules."""
    if not isinstance(rules, list) or not rules:
        raise ValidationError("alert rules must be a non-empty list")
    normalized = [_validate_rule(rule, index) for index, rule in enumerate(rules)]
    names = [str(rule["name"]) for rule in normalized]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValidationError(f"duplicate alert rule names: {', '.join(duplicates)}")
    return normalized


def load_alert_rules_json(text: str) -> list[Record]:
    """Parse and validate alert rules from JSON text.

    Accepts either a bare list of rules or an object with a ``rules``
    list, which is the shape operators tend to keep in a config file.
    """
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"alert rules are not valid JSON: {exc}") from exc
    if isinstance(payload, dict):
        unknown = sorted(set(payload) - {"rules"})
        if unknown:
            raise ValidationError(f"alert rules file has unknown keys: {', '.join(unknown)}")
        payload = payload.get("rules")
    return validate_alert_rules(payload)
