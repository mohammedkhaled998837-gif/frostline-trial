"""Numbered-document upsert shared by the snapshot importers.

Most operational documents import the same way: keyed by their
document number, stamped with the row's own creation/update times,
and guarded so a terminal record (closed, cancelled, retired) is
only ever re-imported identically. That shape was spelled out at
every handler; it lives here once, parameterised by the entity,
the terminal statuses, and the label the guard names.
"""

from __future__ import annotations

from typing import Any

from frostline.interchange_import_common import _terminal_stamped_upsert


def numbered_upsert(
    imp: Any,
    entity: str,
    number: str,
    existing_row: Any,
    *,
    row: dict[str, Any],
    fields: tuple[str, ...],
    values: tuple[Any, ...],
    label: str,
    terminal_statuses: tuple[str, ...],
    guard_stamps: bool = True,
) -> None:
    """Upsert one numbered document, refusing terminal rewrites.

    ``guard_stamps`` includes ``updated_at`` in the terminal
    comparison, so even a stamp-only change against a finished
    record is refused; handlers whose documents carry no update
    stamp in the guard turn it off.
    """
    _terminal_stamped_upsert(
        imp,
        entity,
        number,
        existing_row,
        row=row,
        table=entity,
        fields=fields,
        values=values,
        insert_prefix=("number",),
        prefix_values=(number,),
        label=label,
        terminal_statuses=terminal_statuses,
        include_updated_at=guard_stamps,
    )
