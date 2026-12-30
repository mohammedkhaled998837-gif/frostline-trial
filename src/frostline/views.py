"""Saved searches/views: named filters over the entity lists.

Operators re-run the same list filters all shift -- lots expiring
this week, open claims for one customer, chambers in excursion --
so a view saves one filter under a name, per owner and entity.
Two operators may each keep an "expiring soon" view over lots; a
view marked shared is visible to everyone, but only its owner
edits it (mutations address a view by owner, entity, and name).
Each owner may mark one view per entity as their default, the one
a list opens with; setting a new default clears the old one in the
same transaction, and deleting the default simply leaves none.

The filter is a JSON object of scalar or scalar-list values
(``{"status": "open", "customer": "DELTA", "days": 7}``). It is
validated before it is stored -- identifier-shaped keys, bounded
size, no nested objects, no non-finite numbers -- and stored
canonically (sorted keys, compact separators) so two spellings of
the same filter compare equal. Frostline stores and returns the
filter; applying it to a list stays with the caller, the same
split as report subscriptions and scheduled jobs. An empty filter
is a legitimate view: the whole list, named.

Views are convenience, not evidence, so they can be deleted
outright; every create, update, default change, and deletion is
audited in the same transaction as the change. Cleaning and
stored-row judgement live in :mod:`frostline.views_common`, and
the identity and mutation gate in :mod:`frostline.views_mutation`;
a corrupt stored view fails closed before any mutation writes.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any

from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import ConflictError
from frostline.timeutil import creation_stamps, now_ts
from frostline.validation import require_choice, require_pagination, where_clause
from frostline.views_common import (
    ENTITIES,
    _clean_bool,
    _clean_filter,
    _clean_owner,
    _present,
)
from frostline.views_schema import require_views_schema

__all__ = [
    "ENTITIES",
    "create_view",
    "delete_view",
    "get_default_view",
    "get_view",
    "list_views",
    "set_default_view",
    "update_view",
]


def create_view(
    conn: sqlite3.Connection,
    name: str,
    entity: str,
    *,
    filter_value: Mapping[str, Any] | str | None = None,
    owner: str | None = None,
    shared: bool = False,
    make_default: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Save a named filter for one owner and entity."""
    cleaned_owner, cleaned_entity, cleaned_name, cleaned_actor = _mutation_head(
        conn, name, entity, owner, actor
    )
    _, canonical = _clean_filter(filter_value)
    cleaned_shared = _clean_bool(shared, field="shared")
    cleaned_default = _clean_bool(make_default, field="make_default")
    created = now_ts()
    with transaction(conn):
        clash = fetch_one(
            conn,
            "SELECT id FROM saved_views WHERE owner = ? COLLATE NOCASE "
            "AND entity = ? AND name = ? COLLATE NOCASE",
            (cleaned_owner, cleaned_entity, cleaned_name),
        )
        if clash is not None:
            raise ConflictError(
                f"{cleaned_owner} already has a {cleaned_entity} view named {cleaned_name!r}"
            )
        if cleaned_default:
            _clear_default(conn, cleaned_owner, cleaned_entity)
        conn.execute(
            "INSERT INTO saved_views (name, entity, filter_json, owner, shared, "
            "is_default, created_at, created_by, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned_name,
                cleaned_entity,
                canonical,
                cleaned_owner,
                int(cleaned_shared),
                int(cleaned_default),
                *creation_stamps(created, cleaned_actor),
            ),
        )
        detail = {"shared": cleaned_shared, "is_default": cleaned_default, "filter": canonical}
        _audit(conn, actor, "created", (cleaned_owner, cleaned_entity, cleaned_name), detail)
        row = _view_row(conn, cleaned_owner, cleaned_entity, cleaned_name)
    return _present(row)


def get_view(
    conn: sqlite3.Connection,
    name: str,
    entity: str,
    *,
    owner: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """One view by owner, entity, and name (owner defaults to the actor)."""
    require_views_schema(conn)
    cleaned_owner, cleaned_entity, cleaned_name = _identity(name, entity, owner, actor)
    return _present(_view_row(conn, cleaned_owner, cleaned_entity, cleaned_name))


def list_views(
    conn: sqlite3.Connection,
    *,
    entity: str | None = None,
    owner: str | None = None,
    shared_only: bool = False,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Views by entity, default first, then name.

    With ``owner`` given, the list is what that owner can see:
    their own views plus everyone else's shared ones. Without an
    owner it is every view, the operator-console listing.
    """
    require_views_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if entity is not None:
        clauses.append("entity = ?")
        params.append(require_choice(entity, ENTITIES, field="entity"))
    if owner is not None:
        clauses.append("(owner = ? COLLATE NOCASE OR shared = 1)")
        params.append(_clean_owner(owner, None))
    if _clean_bool(shared_only, field="shared_only"):
        clauses.append("shared = 1")
    rows = fetch_all(
        conn,
        f"{_SELECT} {where_clause(clauses)} "
        "ORDER BY entity, is_default DESC, name COLLATE NOCASE, owner COLLATE NOCASE "
        "LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return [_present(row) for row in rows]


# Identity and the mutation gate live in ``views_mutation`` and
# update, default selection, and deletion in ``views_lifecycle``
# (split for size); re-exported here so callers see one
# saved-views module. The mutation helpers come first:
# ``views_lifecycle`` imports them from here.
from frostline.views_mutation import _SELECT as _SELECT  # noqa: E402, I001, PLC0414
from frostline.views_mutation import _audit as _audit  # noqa: E402, PLC0414
from frostline.views_mutation import _clear_default as _clear_default  # noqa: E402, PLC0414
from frostline.views_mutation import _identity as _identity  # noqa: E402, PLC0414
from frostline.views_mutation import _judged_row as _judged_row  # noqa: E402, PLC0414
from frostline.views_mutation import _mutation_head as _mutation_head  # noqa: E402, PLC0414
from frostline.views_mutation import _record as _record  # noqa: E402, PLC0414
from frostline.views_mutation import _view_mutation as _view_mutation  # noqa: E402, PLC0414
from frostline.views_mutation import _view_row as _view_row  # noqa: E402, PLC0414
from frostline.views_lifecycle import (  # noqa: E402
    delete_view,
    get_default_view,
    set_default_view,
    update_view,
)
