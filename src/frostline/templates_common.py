"""Shared pieces for notification message templates.

Split from :mod:`frostline.templates` at the size seam: input
cleaning and rendering live here, row lookup, stored placeholders,
and presentation live in :mod:`frostline.templates_rows` (re-exported
below), and the register/version writers and renderers live there.
``templates`` re-exports the public names so callers see one module.

The placeholder grammar is deliberately tiny: a name is lowercase
letters, digits, and underscores starting with a letter, written
``{name}``; ``{{`` and ``}}`` are literal braces. There are no
format specs, no attribute access, and no expressions -- a template
is wording, not code, and anything outside the grammar is refused
when the wording is saved, not discovered when an alert fires.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping

from frostline.errors import ValidationError
from frostline.validation import optional_text, refuse_hostile_text

__all__ = [
    "CHANNELS",
    "STATUSES",
    "clean_content",
    "clean_free_text",
    "clean_key",
    "clean_variables",
    "extract_placeholders",
    "present_register",
    "present_version",
    "render_text",
    "stored_placeholders",
    "template_row",
    "version_row",
]

_MAX_SUBJECT = 200
_MAX_BODY = 10_000
_MAX_SMS_BODY = 1_600
_MAX_PLACEHOLDERS = 50
_MAX_VARIABLE_VALUE = 2_000

_KEY_RE = re.compile(r"^[a-z][a-z0-9._-]{0,79}$")


def clean_key(key: object) -> str:
    """Validate a template key and return its canonical lowercase form."""
    # ASCII as typed, not as folded: lowercasing turns lookalikes
    # such as U+212A KELVIN SIGN into ASCII letters.
    if (
        not isinstance(key, str)
        or not key.strip().isascii()
        or not _KEY_RE.fullmatch(key.strip().lower())
    ):
        raise ValidationError(
            "template key must start with a letter and contain only lowercase "
            f"letters, digits, '.', '_' or '-' (at most 80 characters), got {key!r}"
        )
    return key.strip().lower()


def render_text(text: str, values: Mapping[str, str]) -> str:
    """Substitute placeholders and unescape literal braces.

    The text was validated when it was saved, so every placeholder
    is well-formed and every name is present in ``values``.
    """
    pieces: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        doubled = text[index + 1 : index + 2] == char
        if char in "{}" and doubled:
            pieces.append(char)
            index += 2
        elif char == "{":
            closing = text.find("}", index + 1)
            pieces.append(values[text[index + 1 : closing]])
            index = closing + 1
        else:
            pieces.append(char)
            index += 1
    return "".join(pieces)


def _refuse_controls(text: str, *, field: str, allow_newlines: bool) -> None:
    refuse_hostile_text(text, field=field, multiline=allow_newlines)


def clean_free_text(value: str | None, *, field: str, max_length: int = 500) -> str:
    """Optional description/note text, free of controls and surrogates."""
    cleaned = optional_text(value, field=field, max_length=max_length)
    _refuse_controls(cleaned, field=field, allow_newlines=False)
    return cleaned


def clean_content(channel: str, subject: object, body: object) -> tuple[str, str, list[str]]:
    """Validate subject/body for a channel; return them plus placeholders.

    Email needs a subject, SMS forbids one, and a webhook subject
    is optional (an event name, when the receiver wants one).
    """
    cleaned_subject = optional_text(subject, field="subject", max_length=_MAX_SUBJECT)  # type: ignore[arg-type]
    _refuse_controls(cleaned_subject, field="subject", allow_newlines=False)
    if not isinstance(body, str) or not body.strip():
        raise ValidationError("body must not be empty")
    cleaned_body = body.strip()
    limit = _MAX_SMS_BODY if channel == "sms" else _MAX_BODY
    if len(cleaned_body) > limit:
        raise ValidationError(f"body must be at most {limit} characters for {channel}")
    _refuse_controls(cleaned_body, field="body", allow_newlines=True)
    if channel == "email" and not cleaned_subject:
        raise ValidationError("email templates need a subject")
    if channel == "sms" and cleaned_subject:
        raise ValidationError("sms templates have no subject; put the wording in the body")
    placeholders = extract_placeholders(cleaned_subject, field="subject")
    for name in extract_placeholders(cleaned_body, field="body"):
        if name not in placeholders:
            placeholders.append(name)
    if len(placeholders) > _MAX_PLACEHOLDERS:
        raise ValidationError(f"a template may use at most {_MAX_PLACEHOLDERS} placeholders")
    return cleaned_subject, cleaned_body, placeholders


def clean_variables(variables: Mapping[str, object] | None) -> dict[str, str]:
    """Validate render variables; numbers render as their plain text."""
    if variables is None:
        return {}
    if not isinstance(variables, Mapping):
        raise ValidationError(f"variables must be a mapping, got {variables!r}")
    cleaned: dict[str, str] = {}
    for name, value in variables.items():
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
            raise ValidationError(f"variable name {name!r} is not a valid placeholder name")
        if isinstance(value, bool) or not isinstance(value, str | int | float):
            raise ValidationError(f"variable {name} must be text or a number, got {value!r}")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValidationError(f"variable {name} must be a finite number, got {value!r}")
        text = value if isinstance(value, str) else str(value)
        if len(text) > _MAX_VARIABLE_VALUE:
            raise ValidationError(
                f"variable {name} must be at most {_MAX_VARIABLE_VALUE} characters"
            )
        # Newlines may be legitimate in a body value; the renderer
        # separately refuses them in the rendered subject.
        _refuse_controls(text, field=f"variable {name}", allow_newlines=True)
        cleaned[name] = text
    return cleaned


# Row lookup, stored placeholders, and presentation live in
# ``templates_rows`` (split for size); re-exported here so callers
# see one templates-common module. The placeholder grammar and
# vocabularies travel with them to keep the import acyclic; the
# cleaners above resolve them at call time.
from frostline.templates_rows import _NAME_RE as _NAME_RE  # noqa: E402, I001, PLC0414
from frostline.templates_rows import REGISTER_SELECT as REGISTER_SELECT  # noqa: E402, PLC0414
from frostline.templates_rows import (  # noqa: E402
    CHANNELS,
    STATUSES,
    VERSION_SELECT,  # noqa: F401
    extract_placeholders,
    present_register,
    present_version,
    stored_placeholders,
    template_row,
    version_row,
)
