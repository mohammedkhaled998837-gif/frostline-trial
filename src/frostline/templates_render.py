"""Rendering notification message templates: strict and preview.

Split from :mod:`frostline.templates` at the size seam; the
register and version writers live there, the judgement of a render
request lives here, and ``templates`` re-exports these names so
callers see one module.

Rendering is strict in both directions: a missing variable and an
extra variable are both refused, naming the offenders, because a
half-filled alert is worse than no alert and an extra variable
means caller and template have drifted apart. Preview is the one
lenient path -- missing variables become ``<name>`` markers -- and
it works on archived templates, since checking the wording is how
an operator decides whether to reactivate one.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any

from frostline.errors import StateError, ValidationError
from frostline.templates_common import (
    CHANNELS,
    clean_key,
    clean_variables,
    render_text,
    stored_placeholders,
    template_row,
    version_row,
)
from frostline.templates_schema import require_templates_schema
from frostline.validation import require_choice, require_positive_int

__all__ = ["preview_template", "render_template"]


def _render(
    conn: sqlite3.Connection,
    key: str,
    channel: str,
    variables: Mapping[str, object] | None,
    *,
    version: int | None,
    preview: bool,
) -> dict[str, Any]:
    require_templates_schema(conn)
    cleaned_key = clean_key(key)
    cleaned_channel = require_choice(channel, CHANNELS, field="channel")
    row = template_row(conn, cleaned_key, cleaned_channel)
    if str(row["status"]) != "active" and not preview:
        raise StateError(
            f"template {cleaned_key}/{cleaned_channel} is archived and does not render"
        )
    wanted = (
        int(row["current_version"])
        if version is None
        else require_positive_int(version, field="version")
    )
    wording = version_row(conn, int(row["id"]), wanted)
    placeholders = stored_placeholders(wording)
    values = clean_variables(variables)
    extra = sorted(set(values) - set(placeholders))
    if extra:
        raise ValidationError(
            f"template {cleaned_key}/{cleaned_channel} has no placeholder for: " + ", ".join(extra)
        )
    missing = [name for name in placeholders if name not in values]
    if missing and not preview:
        raise ValidationError(
            f"template {cleaned_key}/{cleaned_channel} is missing variables: " + ", ".join(missing)
        )
    for name in missing:
        values[name] = f"<{name}>"
    rendered_body = render_text(str(wording["body"]), values)
    rendered_subject = render_text(str(wording["subject"]), values)
    # A subject becomes a message header downstream: a newline in a
    # variable value must not smuggle extra headers into it.
    if any(ord(char) < 32 or ord(char) == 127 for char in rendered_subject):
        raise ValidationError("rendered subject must not contain control characters")
    result: dict[str, Any] = {
        "key": cleaned_key,
        "channel": cleaned_channel,
        "status": str(row["status"]),
        "version": wanted,
        "subject": rendered_subject,
        "body": rendered_body,
        "placeholders": placeholders,
    }
    if cleaned_channel == "sms":
        result["characters"] = len(rendered_body)
        result["segments"] = 1 if len(rendered_body) <= 160 else -(-len(rendered_body) // 153)
    if preview:
        result["missing"] = missing
    return result


def render_template(
    conn: sqlite3.Connection,
    key: str,
    channel: str,
    variables: Mapping[str, object] | None = None,
    *,
    version: int | None = None,
) -> dict[str, Any]:
    """Render the current (or a named) version with strict variables.

    Missing and extra variables are both refused; an archived
    template does not render.
    """
    return _render(conn, key, channel, variables, version=version, preview=False)


def preview_template(
    conn: sqlite3.Connection,
    key: str,
    channel: str,
    variables: Mapping[str, object] | None = None,
    *,
    version: int | None = None,
) -> dict[str, Any]:
    """Render for eyeballing: missing variables become ``<name>``.

    Extra variables are still refused, and an archived template may
    be previewed. The result lists what was ``missing``.
    """
    return _render(conn, key, channel, variables, version=version, preview=True)
