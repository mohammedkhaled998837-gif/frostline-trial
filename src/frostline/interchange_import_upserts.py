"""Shared upsert statement shapes for snapshot import.

Split from ``interchange_import_guards`` at the upsert seam: the
terminal-state guards stay there, while the field-upsert shapes
that pair a guard with its write live here, so a handler cannot
guard one field list and write another. The guards module
re-exports everything for existing handlers. The guard primitives
consumed here live in ``interchange_import_guard_primitives``,
below both modules, so importing this module direct-first cannot
circle through the guards re-export.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypedDict

from frostline.interchange_import_guard_primitives import (
    _existing_id,
    _guard_child,
    _history_guard,
    _terminal_guard,
    _timestamp,
)
from frostline.sql_identifiers import sql_identifier

if TYPE_CHECKING:
    from typing_extensions import Required, Unpack


class _FieldWriteKwargs(TypedDict, total=False):
    """The write half of a field upsert, forwarded untouched by wrappers."""

    table: Required[str]
    fields: Required[tuple[str, ...]]
    values: Required[tuple[Any, ...]]
    insert_values: Required[tuple[Any, ...]]
    insert_prefix: tuple[str, ...]
    insert_suffix: tuple[str, ...]
    insert_split: int | None
    insert_fields: tuple[str, ...] | None
    before_update: Any


def _field_upsert(
    imp: Any,
    entity: str,
    key: str,
    existing: int | None,
    **write: Unpack[_FieldWriteKwargs],
) -> None:
    """Upsert one row whose update writes ``fields`` from ``values``.

    Insert columns are the natural-key prefix, the fields, and any
    creation-stamp suffix; ``insert_split`` places the suffix inside
    the field list where a stamp interleaves, and ``insert_fields``
    overrides the field list when the update carries a stamp the
    insert spells separately. The update statement is built from
    the field list so handlers never copy the same SET clause shape
    by hand.
    """
    fields = write["fields"]
    insert_fields = write.get("insert_fields")
    insert_split = write.get("insert_split")
    body = fields if insert_fields is None else insert_fields
    if insert_split is None:
        insert_columns = (*write.get("insert_prefix", ()), *body, *write.get("insert_suffix", ()))
    else:
        insert_columns = (
            *write.get("insert_prefix", ()),
            *body[:insert_split],
            *write.get("insert_suffix", ()),
            *body[insert_split:],
        )
    table = sql_identifier(write["table"], field="table")
    insert_columns = tuple(sql_identifier(column, field="column") for column in insert_columns)
    fields = tuple(sql_identifier(field, field="column") for field in fields)
    marks = ", ".join("?" for _ in insert_columns)
    assignments = ", ".join(f"{field} = ?" for field in fields)
    imp.upsert(
        entity,
        key,
        existing,
        insert_sql=(
            f"INSERT INTO {table} ({', '.join(insert_columns)}) "  # noqa: S608
            f"VALUES ({marks})"
        ),
        insert_params=write["insert_values"],
        update_sql=f"UPDATE {table} SET {assignments} WHERE id = ?",  # noqa: S608
        update_params=(*write["values"], existing),
        before_update=write.get("before_update"),
    )


def _history_field_upsert(
    imp: Any,
    entity: str,
    key: str,
    existing_row: Any,
    *,
    label: str,
    **write: Unpack[_FieldWriteKwargs],
) -> None:
    """Field upsert that refuses to rewrite append-only history.

    The guard and the write share ``fields``/``values``/``existing_row``
    so a handler cannot guard one field list and write another, the
    same pairing :func:`_terminal_field_upsert` makes for terminal
    records.
    """
    write["before_update"] = _history_guard(
        existing_row, label=label, fields=write["fields"], values=write["values"]
    )
    _field_upsert(imp, entity, key, _existing_id(existing_row), **write)


def _terminal_field_upsert(  # noqa: PLR0917 - one write shape, spelled once
    imp: Any,
    entity: str,
    key: str,
    existing_row: Any,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
    row: dict[str, Any] | None = None,
    *,
    label: str,
    terminal_statuses: tuple[str, ...],
    table: str | None = None,
    guard_fields: tuple[str, ...] | None = None,
    guard_values: tuple[Any, ...] | None = None,
    key_field: str | None = None,
    insert_prefix: tuple[str, ...] = (),
    insert_suffix: tuple[str, ...] = (),
    insert_split: int | None = None,
    insert_fields: tuple[str, ...] | None = None,
    insert_values: tuple[Any, ...] | None = None,
) -> None:
    """Field upsert that refuses to rewrite a terminal record.

    The guard and the write share ``fields``/``values``/``existing_row``
    so a handler cannot guard one field list and write another;
    ``guard_fields``/``guard_values`` override the guarded pair only
    where the terminal check also covers a stamp the update itself
    does not write (a creation stamp, say). ``table`` defaults to
    the entity, and ``insert_values`` to ``values`` for the plain
    shape whose insert writes exactly the update fields. The
    common stamped shape -- a natural-key column whose value is
    ``key``, the fields, and the row's ``created_at`` (placed by
    ``insert_split`` where the stamp interleaves) -- is derived
    from ``row`` and ``key_field`` instead of being spelled out;
    the stamp is read eagerly, before the upsert is judged, as it
    was when handlers built the insert tuple themselves.
    """
    if insert_values is None:
        if row is not None and key_field is not None:
            if insert_prefix or insert_suffix or insert_fields is not None:
                raise TypeError("row/key_field derive the insert shape; do not also spell it")
            insert_prefix = (key_field,)
            insert_suffix = ("created_at",)
            stamp = _timestamp(row, "created_at")
            insert_values = (
                (key, *values[:insert_split], stamp, *values[insert_split:])
                if insert_split is not None
                else (key, *values, stamp)
            )
        elif (
            row is None
            and key_field is None
            and not insert_prefix
            and not insert_suffix
            and insert_fields is None
        ):
            insert_values = values
        else:
            raise TypeError("insert_values is required for this insert shape")
    _field_upsert(
        imp,
        entity,
        key,
        _existing_id(existing_row),
        table=entity if table is None else table,
        fields=fields,
        values=values,
        insert_prefix=insert_prefix,
        insert_suffix=insert_suffix,
        insert_split=insert_split,
        insert_fields=insert_fields,
        insert_values=insert_values,
        before_update=_terminal_guard(
            existing_row,
            label=label,
            terminal_statuses=terminal_statuses,
            fields=fields if guard_fields is None else guard_fields,
            values=values if guard_values is None else guard_values,
        ),
    )


def _stamped_upsert(
    imp: Any,
    entity: str,
    key: str,
    existing: int | None,
    *,
    row: dict[str, Any],
    table: str,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
    insert_prefix: tuple[str, ...],
    prefix_values: tuple[Any, ...],
    before_update: Any = None,
) -> None:
    """Upsert a document row carrying creation/update stamps.

    The update writes ``fields`` plus the row's ``updated_at``; the
    insert writes the natural-key prefix, the fields, and both
    stamps, so a restored document keeps its original timestamps.
    """
    _field_upsert(
        imp,
        entity,
        key,
        existing,
        table=table,
        fields=(*fields, "updated_at"),
        values=(*values, _timestamp(row, "updated_at")),
        insert_prefix=insert_prefix,
        insert_suffix=("created_at", "updated_at"),
        insert_fields=fields,
        insert_values=(
            *prefix_values,
            *values,
            _timestamp(row, "created_at"),
            _timestamp(row, "updated_at"),
        ),
        before_update=before_update,
    )


def _terminal_stamped_upsert(
    imp: Any,
    entity: str,
    key: str,
    existing_row: Any,
    *,
    row: dict[str, Any],
    table: str,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
    insert_prefix: tuple[str, ...],
    prefix_values: tuple[Any, ...],
    label: str,
    terminal_statuses: tuple[str, ...],
    include_updated_at: bool = False,
) -> None:
    """Stamped upsert that refuses to rewrite a terminal record.

    Most document handlers pair :func:`_stamped_upsert` with a
    :func:`_terminal_guard` before-update over the same fields; the
    pairing lives here so a handler cannot guard one field list and
    write another. ``include_updated_at`` also guards the update
    stamp, for handlers whose terminal check covers it.
    """
    guard_fields = (*fields, "updated_at") if include_updated_at else fields
    guard_values = (*values, _timestamp(row, "updated_at")) if include_updated_at else values
    _stamped_upsert(
        imp,
        entity,
        key,
        _existing_id(existing_row),
        row=row,
        table=table,
        fields=fields,
        values=values,
        insert_prefix=insert_prefix,
        prefix_values=prefix_values,
        before_update=_terminal_guard(
            existing_row,
            label=label,
            terminal_statuses=terminal_statuses,
            fields=guard_fields,
            values=guard_values,
        ),
    )


def _child_upsert(
    imp: Any,
    entity: str,
    key: str,
    existing_row: Any,
    *,
    parent: tuple[str, str, str, tuple[str, ...], str],
    **write: Unpack[_FieldWriteKwargs],
) -> None:
    """Field upsert for a child row, guarded by its parent's state.

    ``parent`` is ``(entity, key, status, terminal_statuses, label)``;
    the guard and the write share ``fields``/``values``/``existing_row``
    so a handler spells the child once instead of twice.
    """
    parent_entity, parent_key, parent_status, terminal_statuses, label = parent
    _guard_child(
        imp,
        parent_entity=parent_entity,
        parent_key=parent_key,
        parent_status=parent_status,
        terminal_statuses=terminal_statuses,
        label=label,
        existing_row=existing_row,
        fields=write["fields"],
        incoming=write["values"],
    )
    _field_upsert(imp, entity, key, _existing_id(existing_row), **write)
