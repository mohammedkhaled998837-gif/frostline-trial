"""Terminal rendering helpers shared by every command group.

Commands return plain dictionaries and lists; this module turns them
into either aligned text tables for operators or JSON for scripts.
Keeping rendering in one place means every command behaves the same
way with ``--json`` and columns line up the same everywhere.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}  # noqa: SIM118


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [row_to_dict(row) for row in rows]


def print_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


def format_table(headers: list[str], rows: list[list[object]]) -> str:
    """Render an aligned plain-text table with a header underline."""
    text_rows = [[_cell(value) for value in row] for row in rows]
    widths = [len(header) for header in headers]
    for row in text_rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def render(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(cells)).rstrip()

    lines = [render(headers), render(["-" * width for width in widths])]
    lines.extend(render(row) for row in text_rows)
    if not text_rows:
        lines.append("(no rows)")
    return "\n".join(lines)


def print_table(headers: list[str], rows: list[list[object]]) -> None:
    print(format_table(headers, rows))


def print_dict_table(columns: list[str], rows: list[dict[str, Any]]) -> None:
    """Print dict rows as a table of ``columns``; missing keys are blank."""
    print_table(columns, [[row.get(column, "") for column in columns] for row in rows])


def print_heading(title: str | None) -> None:
    """Print a section heading, or a blank separator when untitled."""
    print(f"\n{title}:" if title is not None else "")


def print_record(record: dict[str, Any]) -> None:
    """Print one record as aligned ``key: value`` lines."""
    if not record:
        print("(empty)")
        return
    width = max(len(key) for key in record)
    for key in sorted(record):
        print(f"{key.ljust(width)} : {_cell(record[key])}")


def emit(payload: Any, *, as_json: bool) -> None:
    """Print a payload as JSON or as a readable record/list."""
    if as_json:
        print_json(payload)
    elif isinstance(payload, dict):
        print_record(payload)
    elif isinstance(payload, list):
        if payload and isinstance(payload[0], dict):
            headers = list(payload[0].keys())
            print_table(headers, [[item.get(h, "") for h in headers] for item in payload])
        else:
            for item in payload:
                print(item)
            if not payload:
                print("(no rows)")
    else:
        print(payload)


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)
