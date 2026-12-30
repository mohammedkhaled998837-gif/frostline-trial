"""Terminal-state guards for snapshot import.

Split from ``interchange_import_common`` at the guard seam: the
row-field helpers stay there, while the functions that refuse to
rewrite finished history live here. The guard primitives shared
with the upsert shapes live in
``interchange_import_guard_primitives`` and the shapes themselves
in ``interchange_import_upserts``; both are re-exported here, and
the common module re-exports everything for existing handlers.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import StateError, ValidationError
from frostline.interchange_import_guard_primitives import _existing_id as _existing_id  # noqa: PLC0414
from frostline.interchange_import_guard_primitives import _guard_child as _guard_child  # noqa: PLC0414
from frostline.interchange_import_guard_primitives import _guard_terminal as _guard_terminal  # noqa: PLC0414
from frostline.interchange_import_guard_primitives import _history_guard as _history_guard  # noqa: PLC0414
from frostline.interchange_import_guard_primitives import _terminal_guard as _terminal_guard  # noqa: PLC0414
from frostline.interchange_import_guard_primitives import _text as _text  # noqa: PLC0414
from frostline.interchange_import_guard_primitives import _timestamp as _timestamp  # noqa: PLC0414
from frostline.sql_identifiers import sql_identifier


def _guard_numbered_parent(  # noqa: PLR0917 - mirrors _guard_child's shape
    imp: Any,
    parent_entity: str,
    noun: str,
    parent: Any,
    terminal_statuses: tuple[str, ...],
    existing_row: Any,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> None:
    """Child guard for a numbered parent row carrying its own status."""
    _guard_child(
        imp,
        parent_entity=parent_entity,
        parent_key=str(parent["number"]),
        parent_status=str(parent["status"]),
        terminal_statuses=terminal_statuses,
        label=f"{noun} {parent['number']} is {parent['status']}",
        existing_row=existing_row,
        fields=fields,
        incoming=values,
    )


def _check_retired(label: str, status: str, retired_at: str) -> None:
    """Retired status and its stamp must tell the same story."""
    if (status == "retired") != bool(retired_at):
        raise ValidationError(f"{label} is {status} but its retired_at disagrees")


def _pick_candidate(candidates: list[Any], fields: tuple[str, ...], values: tuple[Any, ...]) -> Any:
    """The candidate an incoming row means when a key can repeat.

    A retired record and its live replacement can share a natural
    key (an FX rate retired and re-recorded from the same date);
    the identical row is the one the document means, else the
    first candidate judges the update.
    """
    return next(
        (c for c in candidates if values == tuple(c[field] for field in fields)),
        candidates[0] if candidates else None,
    )


def _consumed_existing(
    consumed: dict[tuple[Any, ...], int], key: tuple[Any, ...], candidates: list[Any]
) -> Any:
    """Consume identical ledger rows one-for-one, never collapsing.

    Append-only ledgers legitimately hold identical rows (two equal
    moves, two equal temperature checks); each incoming row claims
    the next unmatched candidate, and only a row with no candidate
    left is new history.
    """
    index = consumed.get(key, 0)
    consumed[key] = index + 1
    return candidates[index] if index < len(candidates) else None


def _guard_closed_customer(
    imp: Any,
    *,
    customer: Any,
    customer_code: str,
    existing_row: Any,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
    message: str,
) -> None:
    """Refuse new/changed records for a pre-existing closed customer.

    An identical re-import converges, and a customer created by the
    same document restores freely; anything else would reopen
    business the operator closed.
    """
    existing = _existing_id(existing_row)
    current = tuple(existing_row[field] for field in fields) if existing_row is not None else None
    if (
        str(customer["status"]) == "closed"
        and not imp.was_created("customers", customer_code)
        and (existing is None or imp.on_conflict == "update")
        and values != current
    ):
        raise StateError(message)


def _refuse_door_window_overlap(  # noqa: PLR0917 - door-window wording travels together
    imp: Any,
    table: str,
    blocking_status: str,
    status: Any,
    detail_field: str,
    clash: str,
    values: tuple[Any, ...],
    exclude_id: int | None,
) -> None:
    """A blocking door window must not overlap another blocking one.

    Blackouts and maintenance windows share the half-open overlap
    judgement on one door; ``clash`` and ``detail_field`` carry each
    domain's wording (``reason`` / ``work``), and a non-blocking
    incoming window (cancelled, completed) never refuses.
    """
    table = sql_identifier(table, field="table")
    detail_field = sql_identifier(detail_field, field="column")
    if status != blocking_status:
        return
    rows = imp.conn.execute(
        f"SELECT id, starts_at, ends_at, {detail_field} FROM {table} "  # noqa: S608
        "WHERE door_code = ? AND status = ? "
        "AND starts_at < ? AND ends_at > ? ORDER BY starts_at, id",
        (values[0], blocking_status, values[2], values[1]),
    ).fetchall()
    for stored in rows:
        if exclude_id is not None and int(stored["id"]) == exclude_id:
            continue
        raise ValidationError(
            f"dock door {values[0]} {clash} from "
            f"{stored['starts_at']} to {stored['ends_at']} ({stored[detail_field]})"
        )


def _siblings(conn: sqlite3.Connection, table: str, parent_field: str, parent_id: int) -> list[Any]:
    """Existing child rows of one parent, oldest first."""
    table = sql_identifier(table, field="table")
    parent_field = sql_identifier(parent_field, field="column")
    return conn.execute(
        f"SELECT * FROM {table} WHERE {parent_field} = ? ORDER BY id",  # noqa: S608
        (parent_id,),
    ).fetchall()


def _consume_sibling(
    siblings: list[Any],
    consumed: set[int],
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> Any:
    """Claim the next unconsumed sibling identical to the incoming row.

    Ledger children legitimately repeat, so each incoming row
    consumes one matching sibling; no match left means new history.
    """
    row = next(
        (
            sibling
            for sibling in siblings
            if int(sibling["id"]) not in consumed
            and values == tuple(sibling[field] for field in fields)
        ),
        None,
    )
    if row is not None:
        consumed.add(int(row["id"]))
    return row


# Upsert shapes live in ``interchange_import_upserts`` (split for
# size); re-exported here so callers see one module.
from frostline.interchange_import_upserts import _child_upsert as _child_upsert  # noqa: E402, PLC0414
from frostline.interchange_import_upserts import _field_upsert as _field_upsert  # noqa: E402, PLC0414
from frostline.interchange_import_upserts import (  # noqa: E402
    _FieldWriteKwargs as _FieldWriteKwargs,  # noqa: PLC0414
)
from frostline.interchange_import_upserts import (  # noqa: E402
    _history_field_upsert as _history_field_upsert,  # noqa: PLC0414
)
from frostline.interchange_import_upserts import _stamped_upsert as _stamped_upsert  # noqa: E402, PLC0414
from frostline.interchange_import_upserts import (  # noqa: E402
    _terminal_field_upsert as _terminal_field_upsert,  # noqa: PLC0414
)
from frostline.interchange_import_upserts import (  # noqa: E402
    _terminal_stamped_upsert as _terminal_stamped_upsert,  # noqa: PLC0414
)
