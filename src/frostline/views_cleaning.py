"""Cleaning for saved searches/views.

Split out of :mod:`frostline.views_common` (which owns stored-row
judgement) to keep both files focused; the names here are
re-exported from there, so callers keep one import. Every value a
view carries is cleaned here at the boundary. Names and owners
refuse lookalike characters that case-fold onto an ASCII spelling
(the Kelvin sign onto "k"), bidi overrides and invisible padding
that spoof what a name appears to say, and lone surrogates, which
would otherwise crash raw at the sqlite bind. The owner also
refuses a slash: the audit entity id is ``owner/entity/name``, and
a slash in the owner would let two different views share one
audit identity.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import Any

from frostline.errors import ValidationError
from frostline.validation import actor_name
from frostline.validation import refuse_folding_lookalikes as _refuse_folding
from frostline.validation import refuse_hostile_text as _shared_refuse_hostile_text

MAX_FILTER_KEYS = 32
MAX_FILTER_CHARS = 4000
MAX_FILTER_LIST = 50
MAX_FILTER_TEXT = 500
_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")


def _refuse_hostile(text: str, *, field: str) -> None:
    # View text is identity-bearing, so invisible padding goes too.
    _shared_refuse_hostile_text(text, field=field, refuse_invisible=True)


def _clean_name(value: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"view name must be text, got {value!r}")
    _refuse_hostile(value, field="view name")
    _refuse_folding(value, field="view name")
    cleaned = " ".join(value.split())
    if not cleaned or len(cleaned) > 120:
        raise ValidationError("view name must be 1-120 characters")
    return cleaned


def _clean_owner(value: str | None, actor: str | None) -> str:
    if value is None:
        cleaned = _clean_actor(actor)
    else:
        if not isinstance(value, str):
            raise ValidationError(f"view owner must be a name, got {value!r}")
        _refuse_hostile(value, field="view owner")
        _refuse_folding(value, field="view owner")
        cleaned = " ".join(value.split())
        if not cleaned or len(cleaned) > 80:
            raise ValidationError("view owner must be 1-80 characters")
    if "/" in cleaned:
        raise ValidationError(f"view owner must not contain '/', got {cleaned!r}")
    return cleaned


def _clean_actor(actor: str | None) -> str:
    cleaned = actor_name(actor)
    _refuse_hostile(cleaned, field="actor")
    _refuse_folding(cleaned, field="actor")
    return cleaned


def _clean_bool(value: bool, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false, got {value!r}")
    return value


def _clean_scalar(value: object, *, key: str) -> str | int | float | bool | None:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValidationError(f"filter {key!r} must be a finite number, got {value!r}")
        return value
    if isinstance(value, str):
        _refuse_hostile(value, field=f"filter {key!r} text")
        if len(value) > MAX_FILTER_TEXT:
            raise ValidationError(
                f"filter {key!r} text must be at most {MAX_FILTER_TEXT} characters "
                "with no control characters"
            )
        return value
    raise ValidationError(f"filter {key!r} must be a scalar or a list of scalars, got {value!r}")


def _reject_constant(value: str) -> Any:
    raise ValidationError(f"filter must not contain {value}")


def _object_no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError(f"filter key {key!r} is given twice")
        result[key] = value
    return result


def _parse_filter(value: Mapping[str, Any] | str | None) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    if not isinstance(value, str):
        raise ValidationError(f"filter must be a JSON object, got {value!r}")
    try:
        parsed: Any = json.loads(
            value,
            object_pairs_hook=_object_no_duplicates,
            parse_constant=_reject_constant,
        )
    except ValidationError:
        raise
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValidationError(f"filter must be a JSON object, got {value!r}") from exc
    if not isinstance(parsed, dict):
        raise ValidationError(f"filter must be a JSON object, got {value!r}")
    return parsed


def _clean_filter(value: Mapping[str, Any] | str | None) -> tuple[dict[str, Any], str]:
    """Validate a filter and return it with its canonical JSON text."""
    parsed = _parse_filter(value)
    if len(parsed) > MAX_FILTER_KEYS:
        raise ValidationError(f"a filter may have at most {MAX_FILTER_KEYS} keys")
    cleaned: dict[str, Any] = {}
    for key, item in parsed.items():
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
            raise ValidationError(
                f"filter keys must be lowercase identifiers like 'customer_code', got {key!r}"
            )
        if isinstance(item, list):
            if len(item) > MAX_FILTER_LIST:
                raise ValidationError(f"filter {key!r} may list at most {MAX_FILTER_LIST} values")
            cleaned[key] = [_clean_scalar(entry, key=key) for entry in item]
        else:
            cleaned[key] = _clean_scalar(item, key=key)
    canonical = json.dumps(cleaned, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if len(canonical) > MAX_FILTER_CHARS:
        raise ValidationError(f"a filter must fit in {MAX_FILTER_CHARS} characters of JSON")
    return cleaned, canonical
