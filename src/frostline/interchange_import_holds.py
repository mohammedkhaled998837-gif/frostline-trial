"""Hold-register import shared by the snapshot importers.

The customer credit-hold and location quarantine-hold registers
import the same way once their own row heads are judged: release
stamps agree with the status and last update, a released hold is
terminal, and no register entry ends up with two active holds.
That shared tail and import loop live here once, parameterised
by table, key field, field order, wording, register requirement,
and note cleaner; handlers keep their own domain fields. The
category/severity registers (chamber, customer, door, sensor,
and supplier holds) also share their whole row head and import
wiring, so their handlers are bound from one factory below.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.holds_common import HoldCleaners
from frostline.holidaypack_common import clean_actor
from frostline.interchange_import_common import (
    _canonical,
    _canonical_actor,
    _consumed_existing,
    _opt_timestamp,
    _required_timestamp,
    _terminal_field_upsert,
    _text,
)
from frostline.sql_identifiers import sql_identifier
from frostline.validation import require_choice, require_code

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_TERMINAL = ("released",)


def _finish_hold_row(
    row: dict[str, Any],
    head: tuple[Any, ...],
    *,
    noun: str,
    statuses: tuple[str, ...],
    status_field: str,
    clean_note: Callable[..., str],
) -> tuple[Any, ...]:
    """Judge the shared tail after a handler's domain head.

    ``head`` carries the handler's fields in stored order,
    starting with the register code.
    """
    status = require_choice(_text(row, "status"), statuses, field=status_field)
    created = _canonical(row, "created_at", _required_timestamp(row, "created_at"))
    updated = _canonical(row, "updated_at", _required_timestamp(row, "updated_at"))
    label = f"{noun} {head[0]}/{created}"
    if updated < created:
        raise ValidationError(f"{label} was updated before it was created")
    released = _canonical(row, "released_at", _opt_timestamp(row, "released_at"))
    if (status in _TERMINAL) != bool(released):
        raise ValidationError(f"{label} is {status} but its released_at disagrees")
    released_by = _text(row, "released_by")
    release_note = _canonical(
        row, "release_note", clean_note(_text(row, "release_note"), field="release note")
    )
    if status in _TERMINAL:
        if released < created:
            raise ValidationError(f"{label} was released before it was created")
        released_by = _canonical_actor(row, "released_by", clean_actor)
        # Releasing stamps the release and the update in one
        # write, and a released hold cannot change afterwards.
        if released != updated or released_by != _text(row, "updated_by"):
            raise ValidationError(f"{label} release stamps disagree with the last update")
    elif released_by or release_note:
        raise ValidationError(f"{label} is active but carries release stamps")
    return (
        *head,
        status,
        created,
        _canonical_actor(row, "created_by", clean_actor),
        updated,
        _canonical_actor(row, "updated_by", clean_actor),
        released,
        released_by,
        release_note,
    )


def _refuse_second_active(
    imp: _Importer,
    values: tuple[Any, ...],
    exclude_id: int | None,
    *,
    table: str,
    key_field: str,
    fields: tuple[str, ...],
    entity: str,
    hold_name: str,
) -> None:
    """One register entry carries at most one active hold."""
    table = sql_identifier(table, field="table")
    key_field = sql_identifier(key_field, field="column")
    if values[fields.index("status")] != "active":
        return
    key = values[fields.index(key_field)]
    rows = imp.conn.execute(
        f"SELECT id, created_at, reason FROM {table} "  # noqa: S608
        f"WHERE {key_field} = ? AND status = 'active' ORDER BY created_at, id",
        (key,),
    ).fetchall()
    for stored in rows:
        if exclude_id is not None and int(stored["id"]) == exclude_id:
            continue
        raise ValidationError(
            f"{entity} {key} already has active {hold_name} "
            f"since {stored['created_at']} ({stored['reason']})"
        )


def _import_holds(
    imp: _Importer,
    rows: list[Any],
    *,
    table: str,
    key_field: str,
    fields: tuple[str, ...],
    noun: str,
    entity: str,
    hold_name: str,
    restore: str,
    require_register: Callable[..., None],
    hold_row: Callable[[dict[str, Any]], tuple[Any, ...]],
) -> None:
    """Import one hold register, released holds landing first."""
    table = sql_identifier(table, field="table")
    key_field = sql_identifier(key_field, field="column")
    key_index = fields.index(key_field)
    status_index = fields.index("status")
    created_index = fields.index("created_at")
    consumed: dict[tuple[Any, ...], int] = {}
    seen: set[tuple[Any, ...]] = set()
    # Identities the document itself releases: an active hold
    # beside its own released twin is the replacement placed
    # after release, while an active hold claiming a released
    # identity the document does not carry is an older document
    # trying to resurrect it.
    released_keys = {
        (row.get(key_field), row.get("created_at"))
        for row in rows
        if isinstance(row, dict) and row.get("status") in _TERMINAL
    }

    def handle(row: dict[str, Any]) -> None:
        values = hold_row(row)
        # One placing is one identity per status: a document
        # carrying the same released (or active) hold twice is
        # corrupt, not two histories. A released hold beside an
        # active replacement placed in the same second differs
        # in status and stays legitimate.
        identity = (values[key_index], values[created_index], values[status_index])
        if identity in seen:
            raise ValidationError(
                f"{noun} {values[key_index]}/{values[created_index]} "
                f"appears twice as {values[status_index]} in the snapshot"
            )
        seen.add(identity)
        require_register(imp, str(values[key_index]), noun=noun, restore=restore)
        candidates = imp.conn.execute(
            f"SELECT * FROM {table} WHERE {key_field} = ? "  # noqa: S608
            "AND created_at = ? ORDER BY id",
            (values[key_index], values[created_index]),
        ).fetchall()
        identical = [
            stored for stored in candidates if values == tuple(stored[field] for field in fields)
        ]
        existing = _consumed_existing(consumed, values, identical)
        if existing is None and not identical:
            # The same placing, since changed: an active hold the
            # source reworded or released is the one meant. A
            # released hold beside an incoming active one is the
            # replacement, even within one second, so only a
            # release claims the active hold it ends -- or the
            # other ending, which the terminal guard then refuses
            # to rewrite.
            #
            # An incoming active hold claims a standing active
            # one from the same second only when it is that same
            # placing reworded: creator and every placing field
            # but the reason agree. A different local hold that
            # merely shares the place and second -- another
            # creator, or another category, severity, note, or
            # review date beside its different reason -- is not
            # claimed, so the one-active rule below refuses it
            # instead of overwriting the local hold.
            active_candidates = [stored for stored in candidates if stored["status"] == "active"]
            if values[status_index] == "active" and active_candidates:
                mutable = {"reason", "updated_at", "updated_by"}
                existing = next(
                    (
                        stored
                        for stored in active_candidates
                        if all(
                            field in mutable or stored[field] == values[index]
                            for index, field in enumerate(fields)
                        )
                    ),
                    None,
                )
            else:
                existing = next(
                    (stored for stored in candidates if stored["status"] == values[status_index]),
                    next(
                        (stored for stored in candidates if stored["status"] == "active"),
                        candidates[0] if candidates else None,
                    )
                    if values[status_index] in _TERMINAL
                    or (values[key_index], values[created_index]) not in released_keys
                    else None,
                )
        existing_id = int(existing["id"]) if existing is not None else None
        _refuse_second_active(
            imp,
            values,
            existing_id,
            table=table,
            key_field=key_field,
            fields=fields,
            entity=entity,
            hold_name=hold_name,
        )
        _terminal_field_upsert(
            imp,
            table,
            f"{values[key_index]}/{values[created_index]}",
            existing,
            fields,
            values,
            label=f"{noun} {values[key_index]}/{values[created_index]}",
            terminal_statuses=_TERMINAL,
        )

    # Released holds land first: a hold the source released
    # frees the register entry before a replacement active hold
    # is judged against the one-active rule.
    ordered = sorted(
        rows,
        key=lambda row: 0 if isinstance(row, dict) and row.get("status") in _TERMINAL else 1,
    )
    imp._each(table, ordered, handle)


def _category_severity_hold_importer(
    *,
    table: str,
    key_field: str,
    code_label: str,
    fields: tuple[str, ...],
    statuses: tuple[str, ...],
    noun: str,
    status_field: str,
    entity: str,
    hold_name: str,
    restore: str,
    require_register: Callable[..., None],
    cleaners: HoldCleaners,
) -> Callable[[_Importer, list[Any]], None]:
    """Bind one category/severity hold register's import handler.

    The row head is judged in stored order -- register code,
    category, severity, reason, note, review date -- each
    canonical exactly as the service stores it, through the
    register's own cleaner bundle, then the shared tail and
    import loop take over.
    """

    def hold_row(row: dict[str, Any]) -> tuple[Any, ...]:
        code = _canonical(row, key_field, require_code(_text(row, key_field), field=code_label))
        category = _canonical(row, "category", cleaners.category(_text(row, "category")))
        severity = _canonical(row, "severity", cleaners.severity(_text(row, "severity")))
        reason = _canonical(row, "reason", cleaners.reason(_text(row, "reason")))
        note = _canonical(row, "note", cleaners.note(_text(row, "note")))
        review_by = _canonical(row, "review_by", cleaners.review_by(_text(row, "review_by")))
        return _finish_hold_row(
            row,
            (code, category, severity, reason, note, review_by),
            noun=noun,
            statuses=statuses,
            status_field=status_field,
            clean_note=cleaners.note,
        )

    def import_holds(imp: _Importer, rows: list[Any]) -> None:
        _import_holds(
            imp,
            rows,
            table=table,
            key_field=key_field,
            fields=fields,
            noun=noun,
            entity=entity,
            hold_name=hold_name,
            restore=restore,
            require_register=require_register,
            hold_row=hold_row,
        )

    # Handlers are resolved as import_<table> on their module.
    import_holds.__name__ = f"import_{table}"
    import_holds.__qualname__ = f"import_{table}"
    return import_holds
