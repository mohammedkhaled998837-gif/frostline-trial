"""Guard primitives shared by snapshot-import guards and upserts.

The terminal-state guards (``interchange_import_guards``) and the
upsert shapes (``interchange_import_upserts``) both consume these
row-field and refusal helpers. They live here, below both, so
neither module imports the other at load time: the guards module
re-exports the upsert shapes for existing handlers, and that
re-export must not make importing the upserts module direct-first
a circular import. The guards module re-exports these names too,
so existing importers see one module.
"""

from __future__ import annotations

from typing import Any

from frostline.errors import StateError, ValidationError
from frostline.timeutil import normalize_ts, now_ts


def _text(row: dict[str, Any], field: str, *, default: str = "") -> str:
    value = row.get(field, default)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text, got {value!r}")
    return value


def _timestamp(row: dict[str, Any], field: str) -> str:
    raw = _text(row, field)
    return normalize_ts(raw, field=field) if raw else now_ts()


def _guard_child(
    imp: Any,
    *,
    parent_entity: str,
    parent_key: str,
    parent_status: str,
    terminal_statuses: tuple[str, ...],
    label: str,
    existing_row: Any,
    fields: tuple[str, ...],
    incoming: tuple[Any, ...],
) -> None:
    """Refuse new or changed children under a finished parent.

    Restoring finished history into a fresh database still works,
    because the parent arrives in the same document; an identical
    child already on record converges either way.
    """
    if parent_status not in terminal_statuses:
        return
    if imp.was_created(parent_entity, parent_key):
        return
    if existing_row is None:
        raise StateError(f"{label}; children cannot be added to it")
    if imp.on_conflict == "update" and incoming != tuple(existing_row[field] for field in fields):
        raise StateError(f"{label}; its children cannot be rewritten")


def _guard_terminal(
    existing_row: Any,
    *,
    label: str,
    terminal_statuses: tuple[str, ...],
    fields: tuple[str, ...],
    incoming: tuple[Any, ...],
) -> None:
    """Refuse to rewrite or resurrect a record in a terminal state.

    An identical re-import converges (the values already match); any
    difference against a closed, retired, or otherwise finished
    record is the import trying to rewrite history, which the
    services refuse through their own doors too.
    """
    if existing_row is None:
        return
    status = str(existing_row["status"])
    if status not in terminal_statuses:
        return
    current = tuple(existing_row[field] for field in fields)
    if tuple(incoming) != current:
        raise StateError(f"{label} is {status}; snapshot import cannot modify or reopen it")


def _terminal_guard(
    existing_row: Any,
    *,
    label: str,
    terminal_statuses: tuple[str, ...],
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> Any:
    """A before_update refusing to rewrite a terminal record."""

    def before_update() -> None:
        _guard_terminal(
            existing_row,
            label=label,
            terminal_statuses=terminal_statuses,
            fields=fields,
            incoming=values,
        )

    return before_update


def _existing_id(row: Any) -> int | None:
    """The id of an existing row, or None when it is absent."""
    return int(row["id"]) if row is not None else None


def _history_guard(
    existing_row: Any, *, label: str, fields: tuple[str, ...], values: tuple[Any, ...]
) -> Any:
    """A before_update refusing to rewrite append-only history."""

    def before_update() -> None:
        if existing_row is None or values != tuple(  # upsert updates existing rows
            existing_row[field] for field in fields
        ):
            raise StateError(f"{label} is recorded history; snapshot import cannot rewrite it")

    return before_update
