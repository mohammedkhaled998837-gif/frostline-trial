"""Saved-view identity and mutation gate.

Split from :mod:`frostline.views` for size; that module re-exports
these helpers so callers (and ``views_lifecycle``) keep one import.
Every mutation passes the same gate here: schema check, cleaned
owner/entity/name identity, cleaned actor, and the stored row
judged before any write touches it, audited in the same
transaction as the change.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from frostline import audit
from frostline.db import fetch_one, transaction
from frostline.errors import NotFoundError
from frostline.validation import require_choice
from frostline.views_common import (
    ENTITIES,
    _clean_actor,
    _clean_name,
    _clean_owner,
    _present,
)
from frostline.views_schema import require_views_schema

_SELECT = "SELECT * FROM saved_views"
_record = audit.entity_recorder("saved_view", "view")


def _audit(
    conn: sqlite3.Connection,
    actor: str | None,
    suffix: str,
    identity: tuple[str, str, str],
    detail: dict[str, Any],
) -> None:
    owner, entity, name = identity
    _record(conn, actor, suffix, f"{owner}/{entity}/{name}", detail)


def _view_row(conn: sqlite3.Connection, owner: str, entity: str, name: str) -> sqlite3.Row:
    row = fetch_one(
        conn,
        f"{_SELECT} WHERE owner = ? COLLATE NOCASE AND entity = ? AND name = ? COLLATE NOCASE",
        (owner, entity, name),
    )
    if row is None:
        raise NotFoundError(f"{entity} view", f"{owner}/{name}")
    return row


def _identity(name: str, entity: str, owner: str | None, actor: str | None) -> tuple[str, str, str]:
    return (
        _clean_owner(owner, actor),
        require_choice(entity, ENTITIES, field="entity"),
        _clean_name(name),
    )


def _mutation_head(
    conn: sqlite3.Connection, name: str, entity: str, owner: str | None, actor: str | None
) -> tuple[str, str, str, str]:
    """Schema gate, cleaned identity, and cleaned actor, in that order."""
    require_views_schema(conn)
    cleaned_owner, cleaned_entity, cleaned_name = _identity(name, entity, owner, actor)
    return cleaned_owner, cleaned_entity, cleaned_name, _clean_actor(actor)


def _judged_row(
    conn: sqlite3.Connection, owner: str, entity: str, name: str
) -> tuple[sqlite3.Row, dict[str, Any]]:
    """Fetch a stored view and judge it before any write touches it."""
    row = _view_row(conn, owner, entity, name)
    return row, _present(row)


@contextmanager
def _view_mutation(
    conn: sqlite3.Connection, name: str, entity: str, owner: str | None, actor: str | None
) -> Iterator[tuple[tuple[str, str, str, str], sqlite3.Row, dict[str, Any]]]:
    """Open a view mutation: the head checks, then the judged row
    inside its transaction, so default-setting and deletion share
    the gate they both pass before writing."""
    head = _mutation_head(conn, name, entity, owner, actor)
    with transaction(conn):
        row, presented = _judged_row(conn, head[0], head[1], head[2])
        yield head, row, presented


def _clear_default(conn: sqlite3.Connection, owner: str, entity: str) -> None:
    conn.execute(
        "UPDATE saved_views SET is_default = 0 "
        "WHERE owner = ? COLLATE NOCASE AND entity = ? AND is_default = 1",
        (owner, entity),
    )
