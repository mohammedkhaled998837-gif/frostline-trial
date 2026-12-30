"""Stored-row judgement for saved searches/views.

Rows read back are judged against the same canonical shapes that
cleaning produces (see :mod:`frostline.views_cleaning`, whose
cleaners are re-exported from here so callers keep one import): a
hand-edited or half-restored view fails closed with a typed error
instead of presenting a filter nobody saved.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import DatabaseError, ValidationError
from frostline.timeutil import format_ts, parse_ts

ENTITIES = (
    "assets",
    "chambers",
    "claims",
    "contacts",
    "customers",
    "documents",
    "invoices",
    "locations",
    "lots",
    "orders",
    "pallets",
    "returns",
    "suppliers",
)


def _incoherent(row: sqlite3.Row) -> DatabaseError:
    return DatabaseError(f"saved view row {row['id']} is incoherent; refusing to judge it")


def _canonical(cleaner: Any, value: object, row: sqlite3.Row) -> str:
    try:
        cleaned = cleaner(value)
    except ValidationError:
        raise _incoherent(row) from None
    if cleaned != value:
        raise _incoherent(row)
    return str(cleaned)


def _canonical_ts(value: object, row: sqlite3.Row) -> str:
    if not isinstance(value, str):
        raise _incoherent(row)
    try:
        cleaned = format_ts(parse_ts(value))
    except ValidationError:
        raise _incoherent(row) from None
    if cleaned != value:
        raise _incoherent(row)
    return cleaned


def _present(row: sqlite3.Row) -> dict[str, Any]:
    """Present one stored view, judging it against the saved shapes."""
    if row["entity"] not in ENTITIES:
        raise _incoherent(row)
    name = _canonical(_clean_name, row["name"], row)
    owner = _canonical(lambda value: _clean_owner(value, None), row["owner"], row)
    for flag in ("shared", "is_default"):
        if not isinstance(row[flag], int) or row[flag] not in (0, 1):
            raise _incoherent(row)
    try:
        filter_value, canonical = _clean_filter(str(row["filter_json"]))
    except ValidationError as exc:
        raise DatabaseError(
            f"saved view {row['owner']}/{row['entity']}/{row['name']} "
            f"has a corrupt stored filter: {exc}"
        ) from exc
    if canonical != row["filter_json"]:
        raise DatabaseError(
            f"saved view {row['owner']}/{row['entity']}/{row['name']} "
            "has a corrupt stored filter: not in canonical form"
        )
    created_at = _canonical_ts(row["created_at"], row)
    updated_at = _canonical_ts(row["updated_at"], row)
    if updated_at < created_at:
        raise _incoherent(row)
    created_by = _canonical(_clean_actor, row["created_by"], row)
    updated_by = _canonical(_clean_actor, row["updated_by"], row)
    return {
        "id": int(row["id"]),
        "name": name,
        "entity": str(row["entity"]),
        "filter": filter_value,
        "filter_json": canonical,
        "owner": owner,
        "shared": bool(row["shared"]),
        "is_default": bool(row["is_default"]),
        "created_at": created_at,
        "created_by": created_by,
        "updated_at": updated_at,
        "updated_by": updated_by,
    }


# Cleaning lives in views_cleaning, re-exported so callers keep one
# import; _present above reads _clean_name/_clean_owner/_clean_filter/
# _clean_actor back from these bindings at call time.
from frostline.views_cleaning import _KEY_RE as _KEY_RE  # noqa: E402, PLC0414
from frostline.views_cleaning import MAX_FILTER_CHARS as MAX_FILTER_CHARS  # noqa: E402, PLC0414
from frostline.views_cleaning import MAX_FILTER_KEYS as MAX_FILTER_KEYS  # noqa: E402, PLC0414
from frostline.views_cleaning import MAX_FILTER_LIST as MAX_FILTER_LIST  # noqa: E402, PLC0414
from frostline.views_cleaning import MAX_FILTER_TEXT as MAX_FILTER_TEXT  # noqa: E402, PLC0414
from frostline.views_cleaning import _clean_actor as _clean_actor  # noqa: E402, PLC0414
from frostline.views_cleaning import _clean_bool as _clean_bool  # noqa: E402, PLC0414
from frostline.views_cleaning import _clean_filter as _clean_filter  # noqa: E402, PLC0414
from frostline.views_cleaning import _clean_name as _clean_name  # noqa: E402, PLC0414
from frostline.views_cleaning import _clean_owner as _clean_owner  # noqa: E402, PLC0414
from frostline.views_cleaning import _clean_scalar as _clean_scalar  # noqa: E402, PLC0414
from frostline.views_cleaning import _object_no_duplicates as _object_no_duplicates  # noqa: E402, PLC0414
from frostline.views_cleaning import _parse_filter as _parse_filter  # noqa: E402, PLC0414
from frostline.views_cleaning import _refuse_hostile as _refuse_hostile  # noqa: E402, PLC0414
from frostline.views_cleaning import _reject_constant as _reject_constant  # noqa: E402, PLC0414
